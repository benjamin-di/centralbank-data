"""Zero-bloat SDMX 2.1 XML structure and SDMX-CSV observation engine."""

from __future__ import annotations

import csv
import datetime
import io
import json
import re
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as ET

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import (
    DatasetInfo,
    DimensionInfo,
    Observation,
    SeriesData,
    SeriesID,
    normalize_period,
    sanitize_text,
)
from centralbank_data.providers.base import ProviderConfig

if TYPE_CHECKING:
    from centralbank_data.transport import HttpResponse, Transport

_INTEGER_RE = re.compile(r"-?[0-9]{1,3}")
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _pick_en_text(parent: Element, child_local: str) -> str:
    fallback = ""
    for child in parent:
        if _local(child.tag) != child_local:
            continue
        text = sanitize_text(child.text)
        if not text:
            continue
        lang = child.attrib.get(_XML_LANG, "")
        if lang.lower().startswith("en"):
            return text
        if not fallback:
            fallback = text
    return fallback


def parse_dataflows_xml(xml_bytes: bytes, provider: str) -> list[DatasetInfo]:
    """Parse SDMX 2.1 Structure XML dataflows, preserving `<str:Structure>` DSD references."""
    try:
        root = ET.fromstring(xml_bytes)
    except Exception as exc:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Failed to parse SDMX dataflow XML for {provider!r}: {exc}",
        ) from exc

    datasets: list[DatasetInfo] = []
    seen: set[str] = set()
    for el in root.iter():
        if _local(el.tag) != "Dataflow":
            continue
        df_id = el.attrib.get("id", "").strip()
        if not df_id or df_id in seen:
            continue
        seen.add(df_id)
        agency = el.attrib.get("agencyID", "").strip()
        version = el.attrib.get("version", "").strip()
        name = _pick_en_text(el, "Name") or df_id
        desc = _pick_en_text(el, "Description")
        struct_id = ""
        struct_agency = ""
        for sub in el.iter():
            if _local(sub.tag) == "Ref" and sub.attrib.get("class") == "DataStructure":
                struct_id = sub.attrib.get("id", "").strip()
                struct_agency = sub.attrib.get("agencyID", agency).strip()
                break
        datasets.append(
            DatasetInfo(
                provider=provider,
                dataset_id=df_id,
                agency_id=agency,
                name=name,
                version=version,
                structure_id=struct_id,
                structure_agency=struct_agency,
                description=desc,
            )
        )
    datasets.sort(key=lambda d: d.dataset_id)
    return datasets


def parse_dataflows_json(json_bytes: bytes, provider: str) -> list[DatasetInfo]:
    """Parse SDMX-JSON 2.0 dataflows (e.g. BIS /api/v2/structure/dataflow/BIS)."""
    try:
        payload: dict[str, Any] = json.loads(json_bytes.decode("utf-8"))
    except Exception as exc:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Failed to parse SDMX dataflow JSON for {provider!r}: {exc}",
        ) from exc

    raw_dfs = payload.get("data", {}).get("dataflows", [])
    datasets: list[DatasetInfo] = []
    seen: set[str] = set()
    for item in raw_dfs:
        if not isinstance(item, dict):
            continue
        df_id = str(item.get("id", "")).strip()
        if not df_id or df_id in seen:
            continue
        seen.add(df_id)
        agency = str(item.get("agencyID", "")).strip()
        version = str(item.get("version", "")).strip()
        name_val = item.get("name") or df_id
        if isinstance(name_val, dict):
            name = sanitize_text(str(name_val.get("en") or next(iter(name_val.values()), df_id)))
        else:
            name = sanitize_text(str(name_val)) or df_id
        struct_urn = str(item.get("structure", ""))
        struct_id = ""
        struct_agency = agency
        if "=" in struct_urn:
            after_eq = struct_urn.split("=", 1)[1]
            if ":" in after_eq:
                struct_agency, rest = after_eq.split(":", 1)
                struct_id = rest.split("(", 1)[0].strip()
        datasets.append(
            DatasetInfo(
                provider=provider,
                dataset_id=df_id,
                agency_id=agency,
                name=name,
                version=version,
                structure_id=struct_id,
                structure_agency=struct_agency,
            )
        )
    datasets.sort(key=lambda d: d.dataset_id)
    return datasets


def parse_dsd_xml(
    xml_bytes: bytes,
    *,
    code_filter: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[DimensionInfo], int]:
    """Parse SDMX 2.1 DataStructure + referenced Codelists XML into DimensionInfo list."""
    try:
        root = ET.fromstring(xml_bytes)
    except Exception as exc:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Failed to parse SDMX DSD XML: {exc}",
        ) from exc

    # 1. Collect all codelists: id -> [(code_id, code_name)]
    codelists: dict[str, list[tuple[str, str]]] = {}
    for el in root.iter():
        if _local(el.tag) != "Codelist":
            continue
        cl_id = el.attrib.get("id", "").strip()
        if not cl_id:
            continue
        items: list[tuple[str, str]] = []
        for child in el:
            if _local(child.tag) == "Code":
                cid = child.attrib.get("id", "").strip()
                cname = _pick_en_text(child, "Name") or cid
                if cid:
                    items.append((cid, cname))
        codelists[cl_id] = items

    # 2. Collect concept names: concept_id -> name
    concepts: dict[str, str] = {}
    concept_codelists: dict[tuple[str, str], str] = {}  # by scheme, as names repeat between them
    for scheme in root.iter():
        for el in scheme:
            if _local(el.tag) != "Concept":
                continue
            cid = el.attrib.get("id", "").strip()
            cname = _pick_en_text(el, "Name")
            if cid and cname:
                concepts[cid] = cname
            for sub in el.iter():
                if _local(sub.tag) == "Ref" and sub.attrib.get("class") == "Codelist":
                    concept_codelists[(scheme.attrib.get("id", ""), cid)] = sub.attrib["id"]

    # 3. Parse Dimensions in position order
    needle = code_filter.lower().strip() if code_filter else None
    dims: list[DimensionInfo] = []
    max_remaining = 0

    for el in root.iter():
        if _local(el.tag) != "Dimension":
            continue
        dim_id = el.attrib.get("id", "").strip()
        if not dim_id:
            continue
        pos_raw = el.attrib.get("position", "0")
        pos = int(pos_raw) if pos_raw.isdigit() else len(dims) + 1
        cl_id = ""
        concept_id = dim_id
        scheme_id = ""
        # A ConceptRole names a general concept such as "frequency", not the one that has the codes.
        refs = [sub for part in el if _local(part.tag) != "ConceptRole" for sub in part.iter()]
        for sub in refs:
            if _local(sub.tag) == "Ref":
                cls_attr = sub.attrib.get("class", "")
                if cls_attr == "Codelist":
                    cl_id = sub.attrib.get("id", "").strip()
                elif cls_attr == "Concept":
                    concept_id = sub.attrib.get("id", dim_id).strip()
                    scheme_id = sub.attrib.get("maintainableParentID", "")
        cl_id = cl_id or concept_codelists.get((scheme_id, concept_id), "")
        all_codes = codelists.get(cl_id, [])
        if needle:
            filtered = [(c, n) for c, n in all_codes if needle in c.lower() or needle in n.lower()]
        else:
            filtered = all_codes
        total = len(filtered)
        page = filtered[offset : offset + limit]
        if offset + limit < total:
            max_remaining = max(max_remaining, total - (offset + limit))
        dims.append(
            DimensionInfo(
                dimension_id=dim_id,
                position=pos,
                name=concepts.get(concept_id, dim_id),
                codelist_id=cl_id,
                codes=tuple(page),
                total_codes=total,
            )
        )

    dims.sort(key=lambda d: d.position)
    return dims, max_remaining


def _json_en_name(item: dict[str, Any], fallback: str) -> str:
    names = item.get("names")
    if isinstance(names, dict):
        en = names.get("en")
        if isinstance(en, str) and en.strip():
            return sanitize_text(en)
        for v in names.values():
            if isinstance(v, str) and v.strip():
                return sanitize_text(v)
    raw = item.get("name")
    if isinstance(raw, str) and raw.strip():
        return sanitize_text(raw)
    return fallback


def parse_dsd_json(
    json_bytes: bytes,
    *,
    code_filter: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[DimensionInfo], int]:
    """Parse SDMX-JSON 2.0 DataStructure + referenced Codelists into DimensionInfo list."""
    try:
        payload: dict[str, Any] = json.loads(json_bytes.decode("utf-8"))
    except Exception as exc:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Failed to parse SDMX DSD JSON: {exc}",
        ) from exc

    data = payload.get("data", {})
    if not isinstance(data, dict):
        return [], 0

    codelists: dict[str, list[tuple[str, str]]] = {}
    for cl in data.get("codelists", []):
        if not isinstance(cl, dict):
            continue
        cl_id = str(cl.get("id", "")).strip()
        if not cl_id:
            continue
        items: list[tuple[str, str]] = []
        for code in cl.get("codes", []):
            if not isinstance(code, dict):
                continue
            cid = str(code.get("id", "")).strip()
            if cid:
                items.append((cid, _json_en_name(code, cid)))
        codelists[cl_id] = items

    concepts: dict[str, str] = {}
    for cs in data.get("conceptSchemes", []):
        if not isinstance(cs, dict):
            continue
        for c in cs.get("concepts", []):
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id", "")).strip()
            if cid:
                concepts[cid] = _json_en_name(c, cid)

    needle = code_filter.lower().strip() if code_filter else None
    dims: list[DimensionInfo] = []
    max_remaining = 0

    raw_dsds = data.get("dataStructures", [])
    if not isinstance(raw_dsds, list) or not raw_dsds:
        return [], 0
    dsd0 = raw_dsds[0]
    comps = dsd0.get("dataStructureComponents", {}) if isinstance(dsd0, dict) else {}
    dim_list = comps.get("dimensionList", {}) if isinstance(comps, dict) else {}
    raw_dims = dim_list.get("dimensions", []) if isinstance(dim_list, dict) else []

    for idx, dim in enumerate(raw_dims, start=1):
        if not isinstance(dim, dict):
            continue
        dim_id = str(dim.get("id", "")).strip()
        if not dim_id:
            continue
        pos_raw = dim.get("position")
        pos = int(pos_raw) if isinstance(pos_raw, int) else idx
        cl_id = ""
        local_rep = dim.get("localRepresentation")
        if isinstance(local_rep, dict):
            enum_urn = str(local_rep.get("enumeration", ""))
            if "=" in enum_urn and ":" in enum_urn.split("=", 1)[1]:
                _, rest = enum_urn.split("=", 1)[1].split(":", 1)
                cl_id = rest.split("(", 1)[0].strip()
        concept_urn = str(dim.get("conceptIdentity", ""))
        concept_id = concept_urn.rsplit(".", 1)[-1].strip() if "." in concept_urn else dim_id

        all_codes = codelists.get(cl_id, [])
        if needle:
            filtered = [(c, n) for c, n in all_codes if needle in c.lower() or needle in n.lower()]
        else:
            filtered = all_codes
        total = len(filtered)
        page = filtered[offset : offset + limit]
        if offset + limit < total:
            max_remaining = max(max_remaining, total - (offset + limit))
        dims.append(
            DimensionInfo(
                dimension_id=dim_id,
                position=pos,
                name=concepts.get(concept_id, dim_id),
                codelist_id=cl_id,
                codes=tuple(page),
                total_codes=total,
            )
        )

    dims.sort(key=lambda d: d.position)
    return dims, max_remaining


def _first_present(row: dict[str, str], candidates: tuple[str, ...]) -> str | None:
    for col in candidates:
        val = row.get(col)
        if val is not None and val.strip() != "":
            return val.strip()
    return None


_NON_DIMENSION_COLUMNS = frozenset(
    {"DATAFLOW", "LAST UPDATE", "STRUCTURE", "STRUCTURE_ID", "STRUCTURE_NAME", "ACTION"}
)


def _dimension_columns(
    fieldnames: list[str], *, layout: str, period_cols: tuple[str, ...], count: int
) -> list[str]:
    """Return the CSV columns that spell a series key, in key order, for keyless dialects."""
    columns: list[str] = []
    for name in fieldnames:
        if name in period_cols:
            break
        if name.strip().upper() not in _NON_DIMENSION_COLUMNS:
            columns.append(name)
    if layout == "interleaved":
        columns = columns[::2]
    return columns[:count]


def _estat_timestamp(raw: str | None) -> str | None:
    """Convert Eurostat's 'dd/mm/yy HH:MM:SS' LAST UPDATE column to ISO 8601."""
    if not raw:
        return None
    try:
        return datetime.datetime.strptime(raw.strip(), "%d/%m/%y %H:%M:%S").isoformat()
    except ValueError:
        return None


def parse_sdmx_csv(
    csv_text: str,
    *,
    config: ProviderConfig,
    dataset: str,
    expected_key: str | None,
    source_url: str,
    last_updated: str | None,
    fetched_at: str,
    curated_title: str | None = None,
    key_dimensions: int = 0,
    unit_scope: str | None = None,
) -> list[SeriesData]:
    """Parse an SDMX-CSV response into one or more normalized SeriesData objects.

    Multi-series responses (`expected_key=None`) take each key from the key column or, for
    keyless dialects, from the first `key_dimensions` dimension columns.
    """
    stripped = csv_text.lstrip("\ufeff").strip()
    if not stripped:
        if expected_key is None:
            return []
        return [
            SeriesData(
                series_id=f"{config.key}:{dataset}:{expected_key}",
                provider=config.key,
                dataset=dataset,
                key=expected_key,
                title=curated_title or expected_key,
                frequency=expected_key.split(".", 1)[0].upper() if "." in expected_key else "D",
                unit=None,
                unit_multiplier=0,
                source_url=source_url,
                last_updated=last_updated,
                fetched_at=fetched_at,
                observations=(),
            )
        ]

    reader = csv.DictReader(io.StringIO(stripped), delimiter=config.delimiter)
    col_map = config.column_map
    key_cols = col_map.get("key", ("KEY",))
    period_cols = col_map.get("period", ("TIME_PERIOD",))
    value_cols = col_map.get("value", ("OBS_VALUE",))
    status_cols = col_map.get("status", ("OBS_STATUS", "OBS_FLAG"))
    unit_cols = col_map.get("unit", ("UNIT", "UNIT_MEASURE"))
    unit_mult_cols = col_map.get("unit_mult", ("UNIT_MULT",))
    title_cols = col_map.get("title", ("TITLE", "TITLE_COMPL"))
    freq_cols = col_map.get("freq", ("FREQ", "freq"))

    dim_cols = (
        _dimension_columns(
            list(reader.fieldnames or []),
            layout=config.key_layout,
            period_cols=period_cols,
            count=key_dimensions,
        )
        if expected_key is None and config.key_layout
        else []
    )

    def _ambiguous(key: str) -> CentralBankError:
        # Some hubs answer a key that omits a dimension with every matching series at once.
        return CentralBankError(
            ErrorCode.INVALID_ARGUMENT,
            f"Key {key!r} does not identify exactly one series in {config.key}:{dataset}; "
            "spell out every dimension (see cb_describe_dataset).",
        )

    # Everything before the period column identifies the series and is constant within it.
    fieldnames = list(reader.fieldnames or [])
    period_at = next((i for i, name in enumerate(fieldnames) if name in period_cols), 0)
    identity_cols = fieldnames[:period_at] if config.key_layout else []
    expected_identity: tuple[str | None, ...] | None = None
    expected_dims = (
        _dimension_columns(
            fieldnames,
            layout=config.key_layout,
            period_cols=period_cols,
            count=expected_key.count(".") + 1,
        )
        if expected_key is not None and config.key_layout
        else []
    )

    grouped: dict[str, list[dict[str, str]]] = {}
    for row in reader:
        if not row:
            continue
        raw_period = _first_present(row, period_cols)
        if not raw_period:
            continue
        if expected_key is not None:
            s_key = expected_key
            full_key = _first_present(row, key_cols)
            if full_key and full_key.removeprefix(f"{dataset}.").upper() != expected_key.upper():
                raise _ambiguous(expected_key)
            # A keyless dialect must describe the series asked for (NBB omits trailing segments).
            stated = [(row.get(c) or "").strip().upper() for c in expected_dims]
            if stated != expected_key.upper().split(".")[: len(stated)]:
                raise _ambiguous(expected_key)
            identity = tuple(row.get(c) for c in identity_cols)
            if expected_identity is None:
                expected_identity = identity
            elif identity != expected_identity:
                raise _ambiguous(expected_key)
        elif dim_cols:
            s_key = ".".join((row.get(c) or "").strip() for c in dim_cols)
        else:
            raw_key = _first_present(row, key_cols) or ""
            # ECB KEY column is "<DATAFLOW>.<SERIES_KEY>", strip leading "<DATAFLOW>."
            prefix = f"{dataset}."
            s_key = raw_key.removeprefix(prefix)
            if not s_key:
                continue
        grouped.setdefault(s_key, []).append(row)

    results: list[SeriesData] = []
    for s_key, rows in grouped.items():
        first = rows[0]
        freq = (
            _first_present(first, freq_cols) or (s_key.split(".", 1)[0] if "." in s_key else "D")
        ).upper()
        raw_title = _first_present(first, title_cols)
        title = curated_title or sanitize_text(raw_title) or s_key
        raw_unit = _first_present(first, unit_cols)
        units = config.unit_code_map
        unit = (
            units.get(f"{unit_scope or dataset}:{raw_unit}", units.get(raw_unit, raw_unit))
            if raw_unit is not None
            else None
        )
        mult_raw = _first_present(first, unit_mult_cols)
        if mult_raw is None or mult_raw in config.missing_tokens:
            unit_mult = 0
        elif _INTEGER_RE.fullmatch(mult_raw):
            unit_mult = int(mult_raw)
        else:  # guessing would misreport every value by a factor of a thousand or more
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"{config.key} returned an unreadable unit multiplier for {dataset}:{s_key}",
            )

        attrs: dict[str, str] = {}
        for attr_col in ("DECIMALS", "COLLECTION", "TITLE_COMPL"):
            v = first.get(attr_col)
            if v is not None and v.strip():
                attrs[attr_col] = sanitize_text(v)

        obs_list: list[Observation] = []
        for row in rows:
            raw_period = _first_present(row, period_cols)
            if not raw_period:
                continue
            period, dt = normalize_period(raw_period, freq)
            raw_val = _first_present(row, value_cols)
            val: float | None
            if raw_val is None or raw_val in config.missing_tokens:
                val = None
            else:
                try:
                    val = float(raw_val)
                except ValueError:
                    val = None
            status = _first_present(row, status_cols)
            obs_list.append(Observation(period=period, date=dt, value=val, status=status))

        if len({o.period for o in obs_list}) < len(obs_list):
            raise _ambiguous(s_key)
        obs_list.sort(key=lambda o: (o.date, o.period))
        if "actual_until" in col_map:
            named_years = [first[c] or "" for c in col_map["actual_until"] if c in first]
            obs_list, note = _only_actual(
                obs_list, named_years[0] if named_years else None, fetched_at
            )
            if note:
                attrs["projections"] = note
        results.append(
            SeriesData(
                series_id=f"{config.key}:{dataset}:{s_key}",
                provider=config.key,
                dataset=dataset,
                key=s_key,
                title=title,
                frequency=freq,
                unit=unit,
                unit_multiplier=unit_mult,
                source_url=source_url,
                last_updated=last_updated or _estat_timestamp(first.get("LAST UPDATE")),
                fetched_at=fetched_at,
                observations=tuple(obs_list),
                attributes=attrs,
            )
        )
    return results


_SPARE_OBSERVATIONS = 15


def _only_actual(
    observations: list[Observation], actual_until: str | None, fetched_at: str
) -> tuple[list[Observation], str]:
    """Drop projections, which must never be reported as the latest figure.

    The publisher names the last actual year, as "2025" or "FY2024/25". It does not say which of
    the two years a fiscal year is filed under, so only the first is certain to be actual. An
    empty name (None: the dataset has no projections) counts as two years ago.
    """
    today = datetime.date.fromisoformat(fetched_at[:10])
    # Nothing is actual before its period has ended. Regional outlooks name no last year at all,
    # and Zimbabwe reported an exchange rate for March 2027 in 2026.
    limit = yesterday = today - datetime.timedelta(days=1)
    if actual_until is not None:
        named = re.search(r"\d{4}", actual_until)
        limit = min(yesterday, datetime.date(int(named[0]) if named else today.year - 2, 12, 31))
    actual = [o for o in observations if o.date <= limit]
    dropped = sum(o.value is not None for o in observations) - sum(
        o.value is not None for o in actual
    )
    after = limit if limit == yesterday else limit.year
    note = f"{dropped} values after {after} left out: projections, or periods that are not over"
    return actual, note if dropped else ""


class SdmxEngine:
    """Shared SDMX 2.1 engine driven by per-provider TOML dialect profiles."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seed_titles: dict[str, str] = {
            f"{s.dataset}:{s.key}": s.title for s in config.seed_series
        }
        self._seed_units: dict[str, str] = {
            f"{s.dataset}:{s.key}": s.unit for s in config.seed_series if s.unit
        }

    def _named_datasets(self) -> list[DatasetInfo]:
        """Describe the short-named datasets of a publisher whose catalog is not listed."""
        found = []
        for dataset, reference in self._config.dataset_aliases.items():
            agency, dataflow, _ = reference.split(",")
            structure = dataflow.split("@", 1)[0]
            name = self._config.dataset_names.get(dataset, dataset)
            found.append(
                DatasetInfo(
                    provider=self._config.key,
                    dataset_id=dataset,
                    agency_id=agency,
                    name=name,
                    structure_id=structure,
                    structure_agency=agency,
                )
            )
        return found

    def list_dataflows(self) -> list[DatasetInfo]:
        if self._config.dataset_aliases:
            return self._named_datasets()
        url = f"{self._config.base_url.rstrip('/')}/{self._config.dataflow_path.lstrip('/')}"
        accept = (
            "application/json" if self._config.structure_format == "json20" else "application/xml"
        )
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers={**self._config.headers, "Accept": accept},
        )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Dataflow listing for {self._config.key!r} returned HTTP {resp.status_code}.",
            )
        found = (
            parse_dataflows_json(resp.body, self._config.key)
            if self._config.structure_format == "json20"
            else parse_dataflows_xml(resp.body, self._config.key)
        )
        hidden = self._config.hidden_datasets
        return [d for d in found if not (hidden and re.search(hidden, d.dataset_id))]

    def _format_params(self, dataset: str) -> dict[str, str]:
        params = dict(self._config.data_format_params)
        if self._is_complete(dataset):
            params.pop("detail", None)
        return params

    def _is_complete(self, dataset: str) -> bool:
        """Also for "IMF.RES,WEO,9.0.0" and for an edition such as "WEO_2026_APR_VINTAGE"."""
        flow = dataset.split(",")[1] if "," in dataset else dataset
        return any(flow == d or flow.startswith(f"{d}_") for d in self._config.complete_datasets)

    def _resolve_structure_ref(self, dataset_info: DatasetInfo) -> tuple[str, str]:
        """Lazy-resolve DSD `(structure_id, structure_agency)` when allstubs omitted it."""
        if dataset_info.structure_id:
            return (
                dataset_info.structure_id,
                dataset_info.structure_agency or dataset_info.agency_id,
            )
        base_path = self._config.dataflow_path.split("?", 1)[0].rstrip("/")
        if not base_path:
            return "", ""
        url = (
            f"{self._config.base_url.rstrip('/')}/{base_path.lstrip('/')}/{dataset_info.dataset_id}"
        )
        accept = (
            "application/json" if self._config.structure_format == "json20" else "application/xml"
        )
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers={**self._config.headers, "Accept": accept},
            params={"references": "none"},
        )
        if resp.status_code != 200:
            return "", ""
        resolved = (
            parse_dataflows_json(resp.body, self._config.key)
            if self._config.structure_format == "json20"
            else parse_dataflows_xml(resp.body, self._config.key)
        )
        for item in resolved:
            if item.structure_id:
                return item.structure_id, item.structure_agency or item.agency_id
        return "", ""

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        struct_id, agency = self._resolve_structure_ref(dataset_info)
        if not struct_id:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Dataset {dataset_info.dataset_id!r} has no DSD structure reference.",
            )
        agency = agency or dataset_info.agency_id
        path = self._config.dsd_path_template.format(
            agency=agency,
            structure_id=struct_id,
        )
        url = f"{self._config.base_url.rstrip('/')}/{path.lstrip('/')}"
        accept = (
            "application/json" if self._config.structure_format == "json20" else "application/xml"
        )
        headers = {**self._config.headers, "Accept": accept}
        try:
            resp = self._transport.get(
                url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                headers=headers,
                params={"references": self._config.structure_references},
            )
        except CentralBankError as exc:
            if exc.code != ErrorCode.RESPONSE_TOO_LARGE:
                raise
            resp = self._transport.get(
                url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                headers=headers,
                params={"references": "none"},
            )
        if resp.status_code == 404:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"DSD {struct_id!r} not found for {self._config.key!r}.",
            )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"DSD fetch for {self._config.key!r} returned HTTP {resp.status_code}.",
            )
        if self._config.structure_format == "json20":
            return parse_dsd_json(resp.body, code_filter=code_filter, limit=limit, offset=offset)
        return parse_dsd_xml(resp.body, code_filter=code_filter, limit=limit, offset=offset)

    def _handle_data_status(self, status_code: int, target: str) -> None:
        if status_code == 404:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Series or dataset not found: {target}.",
            )
        if status_code in {400, self._config.bad_key_status}:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid dataset, series key or dimension count: {target}.",
            )
        if status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Upstream {self._config.key!r} returned HTTP {status_code} for {target}.",
            )

    def _get_full_series(
        self, url: str, headers: dict[str, str], dataset: str
    ) -> tuple[HttpResponse, str | None]:
        """Request complete history; return `(response, metadata CSV if it was cut down)`.

        Long attribute text repeated on every row can exceed the byte cap. The cut-down form
        drops every attribute, including the unit and its multiplier, so those are read from one
        complete row per series. Without them USD 123 billion would be reported as USD 123.
        """

        def _get(extra: dict[str, str]) -> HttpResponse:
            return self._transport.get(
                url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                headers=headers,
                params={**self._format_params(dataset), **extra},
            )

        try:
            return _get({}), None
        except CentralBankError as exc:
            if exc.code != ErrorCode.RESPONSE_TOO_LARGE or not self._config.compact_params:
                raise
        described = _get({"lastNObservations": "1"})
        self._handle_data_status(described.status_code, url)
        return _get(self._config.compact_params), described.text()

    def _restore_metadata(self, series: SeriesData, metadata: str) -> SeriesData:
        """Copy unit, multiplier and title onto a cut-down series, or refuse to return it.

        The describing row must belong to this very series and state a multiplier; a guess here
        would misreport every value by a factor of a thousand or more.
        """
        columns = self._config.column_map
        reader = csv.DictReader(
            io.StringIO(metadata.lstrip("\ufeff").strip()), delimiter=self._config.delimiter
        )
        key_columns = _dimension_columns(
            list(reader.fieldnames or []),
            layout=self._config.key_layout,
            period_cols=columns.get("period", ("TIME_PERIOD",)),
            count=series.key.count(".") + 1,
        )
        for row in reader:
            key = ".".join((row.get(c) or "").strip() for c in key_columns)
            multiplier = _first_present(row, columns.get("unit_mult", ("UNIT_MULT",)))
            unit = _first_present(row, columns.get("unit", ("UNIT_MEASURE",)))
            if key.upper() != series.key.upper():
                continue
            if multiplier is None or not _INTEGER_RE.fullmatch(multiplier):
                break
            title = sanitize_text(_first_present(row, columns.get("title", ("TITLE",))))
            return replace(
                series,
                title=self._seed_titles.get(f"{series.dataset}:{series.key}")
                or title
                or series.title,
                unit=self._config.unit_code_map.get(unit, unit) if unit else None,
                unit_multiplier=int(multiplier),
                attributes={**series.attributes, "omitted": "per-observation status"},
            )
        raise CentralBankError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"Upstream {self._config.key!r} did not state the scale of {series.series_id}.",
        )

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        path = self._config.data_path_template.format(
            dataset=self._dataset_ref(series_id.dataset),
            key=series_id.key,
        )
        url = f"{self._config.base_url.rstrip('/')}/{path.lstrip('/')}"
        headers = dict(self._config.headers)
        if if_modified_since and self._config.trust_last_modified:
            headers["If-Modified-Since"] = if_modified_since
        if etag:
            headers["If-None-Match"] = etag

        resp, metadata = self._get_full_series(url, headers, series_id.dataset)
        if resp.status_code == 304:
            return (
                None,
                resp.headers.get("last-modified", if_modified_since),
                resp.headers.get("etag", etag),
            )

        self._handle_data_status(resp.status_code, str(series_id))
        last_mod = self._last_modified(resp)
        resp_etag = resp.headers.get("etag")
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        source_url = self._config.source_url(
            dataset=series_id.dataset,
            key=series_id.key,
        )
        curated_title = self._seed_titles.get(
            f"{self._short_name(series_id.dataset)}:{series_id.key}"
        )

        def _parse(csv_text: str) -> list[SeriesData]:
            return parse_sdmx_csv(
                csv_text,
                config=self._config,
                unit_scope=self._short_name(series_id.dataset),
                dataset=series_id.dataset,
                expected_key=series_id.key,
                source_url=source_url,
                last_updated=last_mod,
                fetched_at=fetched_at,
                curated_title=curated_title,
            )

        parsed = _parse(resp.text())
        if not parsed:
            raise CentralBankError(
                ErrorCode.NOT_FOUND, f"No observations returned for {series_id}."
            )
        if metadata is not None:
            parsed = [self._restore_metadata(parsed[0], metadata)]
        return self._with_curated_unit(parsed[0]), last_mod, resp_etag

    def _last_modified(self, resp: HttpResponse) -> str | None:
        return resp.headers.get("last-modified") if self._config.trust_last_modified else None

    def _dataset_ref(self, dataset: str) -> str:
        """Return the identifier the publisher expects in a data request."""
        aliases = self._config.dataset_aliases
        if not aliases or "," in dataset:  # a full `agency,dataflow,version` is used as it is
            return dataset
        if dataset not in aliases:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Unknown dataset {dataset!r} for {self._config.key!r}; use one of "
                f"{sorted(aliases)} or a full 'agency,dataflow,version'.",
            )
        return aliases[dataset]

    def _short_name(self, dataset: str) -> str:
        """Return our short name for a dataset, however it was referred to."""
        wanted = dataset.split(",")[:2]
        for alias, reference in self._config.dataset_aliases.items():
            if reference.split(",")[:2] == wanted:
                return alias
        return dataset

    def _with_curated_unit(self, series: SeriesData) -> SeriesData:
        """Correct a multiplier known to be wrong and fill a unit the response omitted."""
        scale = self._config.unit_multipliers.get(
            f"{self._short_name(series.dataset)}:{series.unit}"
        )
        if scale is not None:
            series = replace(series, unit_multiplier=scale)
        if series.unit is not None:
            return series
        unit = self._seed_units.get(f"{series.dataset}:{series.key}")
        return series if unit is None else replace(series, unit=unit)

    def fetch_series_union(
        self,
        dataset: str,
        union_key: str,
    ) -> tuple[dict[str, SeriesData], str | None, str | None]:
        """Fetch multiple exact series sharing a single-dimension '+' union in one HTTP call."""
        path = self._config.data_path_template.format(
            dataset=self._dataset_ref(dataset), key=union_key
        )
        url = f"{self._config.base_url.rstrip('/')}/{path.lstrip('/')}"
        resp, metadata = self._get_full_series(url, dict(self._config.headers), dataset)
        self._handle_data_status(resp.status_code, f"{self._config.key}:{dataset}:{union_key}")
        last_mod = self._last_modified(resp)
        resp_etag = resp.headers.get("etag")
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()

        def _parse(csv_text: str) -> list[SeriesData]:
            return parse_sdmx_csv(
                csv_text,
                config=self._config,
                unit_scope=self._short_name(dataset),
                dataset=dataset,
                expected_key=None,
                source_url="",
                last_updated=last_mod,
                fetched_at=fetched_at,
                curated_title=None,
                key_dimensions=union_key.count(".") + 1,
            )

        parsed = _parse(resp.text())
        if metadata is not None:
            parsed = [self._restore_metadata(item, metadata) for item in parsed]
        by_key: dict[str, SeriesData] = {}
        for item in parsed:
            src_url = self._config.source_url(dataset=dataset, key=item.key)
            curated = self._seed_titles.get(f"{self._short_name(dataset)}:{item.key}")
            by_key[item.key] = self._with_curated_unit(
                replace(item, title=curated or item.title, source_url=src_url)
            )
        return by_key, last_mod, resp_etag

    def select_series(
        self,
        dataset: str,
        key_pattern: str,
        *,
        start: datetime.date | None = None,
        end: datetime.date | None = None,
        last_n: int | None = None,
    ) -> list[SeriesData]:
        if start is None and last_n is None:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                "select() requires either start or last_n to bound response size.",
            )
        whole_dataset = key_pattern.lower() == "all"
        if whole_dataset and not self._config.has_key_col:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"{self._config.key!r} needs one key segment per dimension, for example 'M..771'.",
            )
        path = self._config.data_path_template.format(
            dataset=self._dataset_ref(dataset), key=key_pattern
        )
        url = f"{self._config.base_url.rstrip('/')}/{path.lstrip('/')}"
        params = self._format_params(dataset)
        if start is not None:
            params["startPeriod"] = start.isoformat()
        if end is not None:
            params["endPeriod"] = end.isoformat()
        # Projections and mistaken future periods come last and are dropped after the answer. Where
        # a last actual year is stated it can be long ago (Sudan's unemployment: 2011).
        spare = _SPARE_OBSERVATIONS if "actual_until" in self._config.column_map else 0
        if last_n is not None and not self._is_complete(dataset):
            params["lastNObservations"] = str(last_n + spare)

        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=dict(self._config.headers),
            params=params,
        )
        self._handle_data_status(resp.status_code, f"{self._config.key}:{dataset}:{key_pattern}")
        last_mod = self._last_modified(resp)
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        source_url = self._config.source_url(dataset=dataset, key=key_pattern)
        is_exact_key = (
            not whole_dataset
            and "*" not in key_pattern
            and "+" not in key_pattern
            and ".." not in key_pattern
            and not key_pattern.startswith(".")
            and not key_pattern.endswith(".")
        )
        parsed = parse_sdmx_csv(
            resp.text(),
            config=self._config,
            unit_scope=self._short_name(dataset),
            dataset=dataset,
            expected_key=key_pattern if is_exact_key else None,
            source_url=source_url,
            last_updated=last_mod,
            fetched_at=fetched_at,
            key_dimensions=key_pattern.count(".") + 1,
        )
        if last_n is not None and spare:
            parsed = [replace(item, observations=item.observations[-last_n:]) for item in parsed]
        return [self._with_curated_unit(series) for series in parsed]
