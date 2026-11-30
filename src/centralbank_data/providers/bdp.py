"""Banco de Portugal (BPstat) documented /data/v1 JSON-stat 2.0 provider."""

from __future__ import annotations

import datetime
import json
from typing import Any

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import (
    DatasetInfo,
    DimensionInfo,
    Observation,
    SearchHit,
    SeriesData,
    SeriesID,
    normalize_period,
    sanitize_text,
)
from centralbank_data.providers.base import ProviderConfig
from centralbank_data.transport import Transport

_MAX_FILTER_SCAN_PAGES = 3
_UPSTREAM_PAGE_SIZE = 100

_PERIODICITY_MAP: dict[str, str] = {
    "daily": "D",
    "weekly": "W",
    "monthly": "M",
    "quarterly": "Q",
    "semi-annual": "S",
    "annual": "A",
}


def _extract_series_title(item: dict[str, Any]) -> str:
    """Build a readable English title from a BPstat /api/series/ or /data/v1/series/ item."""
    for key in ("label", "description", "short_label"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return sanitize_text(val)
    parts: list[str] = []
    for mc in item.get("membercombination", []):
        if not isinstance(mc, dict):
            continue
        member = mc.get("member")
        if not isinstance(member, dict):
            continue
        title_obj = member.get("title")
        if isinstance(title_obj, dict):
            en = title_obj.get("EN") or title_obj.get("en")
            if isinstance(en, str) and en.strip():
                parts.append(sanitize_text(en))
    if parts:
        return " — ".join(parts[:5])
    return str(item.get("id", ""))


def parse_bpstat_jsonstat(
    payload: dict[str, Any],
    *,
    series_id: SeriesID,
    title: str,
    source_url: str,
    last_updated: str | None,
    fetched_at: str,
) -> SeriesData:
    """Parse a single-series BPstat /data/v1 JSON-stat 2.0 payload into SeriesData."""
    dimensions = payload.get("dimension")
    if not isinstance(dimensions, dict) or "reference_date" not in dimensions:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"BPstat JSON-stat payload missing 'reference_date' dimension for {series_id}.",
        )

    # Infer frequency & unit from single-category metadata dimensions
    freq = "D"
    unit: str | None = None
    for dim_key, dim_val in dimensions.items():
        if dim_key == "reference_date" or not isinstance(dim_val, dict):
            continue
        cat = dim_val.get("category")
        if not isinstance(cat, dict):
            continue
        lbls = cat.get("label")
        if not isinstance(lbls, dict):
            continue
        for lbl_raw in lbls.values():
            if not isinstance(lbl_raw, str):
                continue
            low = lbl_raw.strip().lower()
            if low in _PERIODICITY_MAP:
                freq = _PERIODICITY_MAP[low]
            elif dim_key == "70" or "percent" in low or "euro" in low or "index" in low:
                unit = sanitize_text(lbl_raw)

    ref_dim = dimensions["reference_date"]
    ref_cat = ref_dim.get("category", {}) if isinstance(ref_dim, dict) else {}
    raw_index = ref_cat.get("index")
    dates: list[str]
    if isinstance(raw_index, list):
        dates = [str(d) for d in raw_index]
    elif isinstance(raw_index, dict):
        dates = [str(k) for k, _ in sorted(raw_index.items(), key=lambda kv: int(kv[1]))]
    else:
        dates = []

    raw_values = payload.get("value")
    values_by_idx: dict[int, Any] = {}
    if isinstance(raw_values, list):
        for i, v in enumerate(raw_values):
            values_by_idx[i] = v
    elif isinstance(raw_values, dict):
        for k, v in raw_values.items():
            if str(k).isdigit():
                values_by_idx[int(k)] = v

    raw_status = payload.get("status")
    status_by_idx: dict[int, str] = {}
    if isinstance(raw_status, dict):
        for k, v in raw_status.items():
            if str(k).isdigit() and v is not None:
                status_by_idx[int(k)] = str(v)

    obs_by_period: dict[str, Observation] = {}
    for idx, raw_date in enumerate(dates):
        raw_val = values_by_idx.get(idx)
        val: float | None
        if raw_val is None or raw_val == "":
            val = None
        else:
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                val = None
        period, dt = normalize_period(raw_date, freq)
        obs_by_period[period] = Observation(
            period=period,
            date=dt,
            value=val,
            status=status_by_idx.get(idx),
        )

    observations = tuple(sorted(obs_by_period.values(), key=lambda o: (o.date, o.period)))
    return SeriesData(
        series_id=str(series_id),
        provider=series_id.provider,
        dataset=series_id.dataset,
        key=series_id.key,
        title=title,
        frequency=freq,
        unit=unit,
        unit_multiplier=0,
        source_url=source_url,
        last_updated=last_updated,
        fetched_at=fetched_at,
        observations=observations,
    )


class BdpProvider:
    """Banco de Portugal BPstat provider using documented /data/v1 JSON-stat endpoints."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seed_by_id = {f"{s.dataset}:{s.key}": s for s in config.seed_series}

    @property
    def config(self) -> ProviderConfig:
        return self._config

    def _headers(self) -> dict[str, str]:
        return {"Accept": "application/json"}

    def seed_hits(self) -> list[SearchHit]:
        return [
            SearchHit(
                kind="series",
                provider=self._config.key,
                id=s.series_id(self._config.key),
                title=s.title,
                dataset=s.dataset,
                frequency=s.frequency,
                unit=s.unit,
            )
            for s in self._config.seed_series
        ]

    def list_dataflows(self) -> list[DatasetInfo]:
        """Index the 63 real BPstat domains (`has_series: true`) as datasets."""
        url = f"{self._config.base_url.rstrip('/')}/data/v1/domains/"
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=self._headers(),
            params={"lang": "EN"},
        )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"BPstat domains listing returned HTTP {resp.status_code}.",
            )
        raw_domains: list[dict[str, Any]] = json.loads(resp.text())
        datasets: list[DatasetInfo] = []
        for item in raw_domains:
            if not isinstance(item, dict) or not item.get("has_series"):
                continue
            dom_id = str(item.get("id", "")).strip()
            if not dom_id:
                continue
            label = sanitize_text(str(item.get("label") or dom_id))
            desc = sanitize_text(str(item.get("description") or ""))
            datasets.append(
                DatasetInfo(
                    provider=self._config.key,
                    dataset_id=dom_id,
                    agency_id="BDP",
                    name=label,
                    description=desc,
                )
            )
        datasets.sort(key=lambda d: int(d.dataset_id) if d.dataset_id.isdigit() else 0)
        return datasets

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        """List series in a BPstat domain, mapping offset/limit to upstream pages safely."""
        dom_id = dataset_info.dataset_id.strip()
        if not dom_id.isdigit():
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"BPstat domain dataset id must be numeric; got {dom_id!r}.",
            )
        base_url = f"{self._config.base_url.rstrip('/')}/api/series/"

        if not code_filter:
            # Map offset/limit directly onto a single upstream page (1-indexed, max 100)
            page_size = min(max(limit, 1), _UPSTREAM_PAGE_SIZE)
            page_idx = (offset // page_size) + 1
            local_start = offset % page_size
            resp = self._transport.get(
                base_url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                headers=self._headers(),
                params={
                    "domain_ids": dom_id,
                    "lang": "EN",
                    "page": str(page_idx),
                    "page_size": str(page_size),
                },
            )
            if resp.status_code == 404:
                raise CentralBankError(ErrorCode.NOT_FOUND, f"BPstat domain not found: {dom_id}.")
            if resp.status_code != 200:
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"BPstat domain {dom_id} series listing returned HTTP {resp.status_code}.",
                )
            payload: dict[str, Any] = json.loads(resp.text())
            data_items = payload.get("data", [])
            has_next = bool((payload.get("links") or {}).get("next"))
            codes = [
                (str(it["id"]), _extract_series_title(it))
                for it in data_items
                if isinstance(it, dict) and it.get("id") is not None
            ]
            page_codes = codes[local_start : local_start + limit]
            remaining = (len(codes) - (local_start + len(page_codes))) + (1 if has_next else 0)
            return [
                DimensionInfo(
                    dimension_id="SERIES_ID",
                    position=1,
                    name=f"BPstat Series ID (domain {dom_id})",
                    codelist_id=f"BDP_DOMAIN_{dom_id}",
                    codes=tuple(page_codes),
                    total_codes=offset + len(page_codes) + remaining,
                )
            ], remaining

        # Filtered search: scan at most _MAX_FILTER_SCAN_PAGES to avoid hanging on 16k-series domains
        needle = code_filter.lower().strip()
        matched: list[tuple[str, str]] = []
        truncated = False
        for page_idx in range(1, _MAX_FILTER_SCAN_PAGES + 1):
            resp = self._transport.get(
                base_url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                headers=self._headers(),
                params={
                    "domain_ids": dom_id,
                    "lang": "EN",
                    "page": str(page_idx),
                    "page_size": str(_UPSTREAM_PAGE_SIZE),
                },
            )
            if resp.status_code != 200:
                break
            payload = json.loads(resp.text())
            for it in payload.get("data", []):
                if not isinstance(it, dict) or it.get("id") is None:
                    continue
                sid_str = str(it["id"])
                title = _extract_series_title(it)
                if needle in sid_str.lower() or needle in title.lower():
                    matched.append((sid_str, title))
            has_next = bool((payload.get("links") or {}).get("next"))
            if not has_next:
                break
            if page_idx == _MAX_FILTER_SCAN_PAGES:
                truncated = True

        total = len(matched)
        page_codes = matched[offset : offset + limit]
        remaining = max(0, total - (offset + limit))
        dim_name = (
            f"BPstat Series ID (domain {dom_id}; scanned first {_MAX_FILTER_SCAN_PAGES * _UPSTREAM_PAGE_SIZE} series)"
            if truncated
            else f"BPstat Series ID (domain {dom_id})"
        )
        return [
            DimensionInfo(
                dimension_id="SERIES_ID",
                position=1,
                name=dim_name,
                codelist_id=f"BDP_DOMAIN_{dom_id}",
                codes=tuple(page_codes),
                total_codes=total,
            )
        ], remaining

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        """Fetch deduplicated full history via /data/v1/series/ -> JSON-stat dataset."""
        dom_id = series_id.dataset.strip()
        key = series_id.key.strip()
        if not dom_id.isdigit() or not key.isdigit():
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid BPstat series_id {series_id}; expected 'bdp:<domain_id>:<numeric_series_id>'.",
            )

        base = self._config.base_url.rstrip("/")
        meta_resp = self._transport.get(
            f"{base}/data/v1/series/",
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=self._headers(),
            params={"series_ids": key, "lang": "EN"},
        )
        if meta_resp.status_code == 404:
            raise CentralBankError(ErrorCode.NOT_FOUND, f"BPstat series not found: {series_id}.")
        if meta_resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"BPstat series metadata returned HTTP {meta_resp.status_code} for {series_id}.",
            )
        meta_raw = json.loads(meta_resp.text())
        meta_list = meta_raw if isinstance(meta_raw, list) else meta_raw.get("data", [])
        if not meta_list or not isinstance(meta_list[0], dict):
            raise CentralBankError(ErrorCode.NOT_FOUND, f"BPstat series not found: {series_id}.")
        meta = meta_list[0]
        domain_ids = [str(d) for d in meta.get("domain_ids", [])]
        if domain_ids and dom_id not in domain_ids:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"BPstat series {key} does not belong to domain {dom_id} (belongs to {domain_ids}).",
            )
        dataset_uuid = str(meta.get("dataset_id", "")).strip()
        if not dataset_uuid:
            raise CentralBankError(
                ErrorCode.INTERNAL_ERROR,
                f"BPstat series {key} metadata missing dataset_id.",
            )

        headers = self._headers()
        if if_modified_since:
            headers["If-Modified-Since"] = if_modified_since
        if etag:
            headers["If-None-Match"] = etag
        ds_url = f"{base}/data/v1/domains/{dom_id}/datasets/{dataset_uuid}/"
        ds_resp = self._transport.get(
            ds_url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=headers,
            params={"lang": "EN", "series_ids": key},
        )
        if ds_resp.status_code == 304:
            return (
                None,
                ds_resp.headers.get("last-modified", if_modified_since),
                ds_resp.headers.get("etag", etag),
            )
        if ds_resp.status_code == 404:
            raise CentralBankError(ErrorCode.NOT_FOUND, f"BPstat dataset not found: {series_id}.")
        if ds_resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"BPstat dataset returned HTTP {ds_resp.status_code} for {series_id}.",
            )

        seed = self._seed_by_id.get(f"{dom_id}:{key}")
        title = seed.title if seed else _extract_series_title(meta)
        last_updated = meta.get("obs_updated_at") or ds_resp.headers.get("last-modified")
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        source_url = self._config.source_url_template.format(dataset=dom_id, key=key)
        series = parse_bpstat_jsonstat(
            json.loads(ds_resp.text()),
            series_id=series_id,
            title=title,
            source_url=source_url,
            last_updated=str(last_updated) if last_updated else None,
            fetched_at=fetched_at,
        )
        return series, ds_resp.headers.get("last-modified"), ds_resp.headers.get("etag")

    def select_series(
        self,
        dataset: str,
        key_pattern: str,
        *,
        start: datetime.date | None = None,
        end: datetime.date | None = None,
        last_n: int | None = None,
    ) -> list[SeriesData]:
        raise CentralBankError(
            ErrorCode.INVALID_ARGUMENT,
            "Wildcard select() is not supported for BPstat; pass exact 'bdp:<domain_id>:<series_id>' to get_series().",
        )
