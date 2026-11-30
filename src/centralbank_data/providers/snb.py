"""Swiss National Bank (SNB) Data Portal Cube REST/CSV provider."""

from __future__ import annotations

import csv
import datetime
import io
import json
import re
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

_PER_100_RE = re.compile(r"^[A-Z]{3}100$")


def _parse_dim_key(key: str) -> list[tuple[str, str]]:
    """Parse `D0=LZ` or `D0=M0,D1=USD1` into `[('D0', 'LZ'), ...]`."""
    pairs: list[tuple[str, str]] = []
    for part in key.split(","):
        part = part.strip()
        if "=" not in part:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid SNB key {key!r}; expected 'D0=<val>' or 'D0=<v0>,D1=<v1>'.",
            )
        dim_id, val = part.split("=", 1)
        pairs.append((dim_id.strip(), val.strip()))
    return pairs


def _build_dim_sel(pairs: list[tuple[str, str]]) -> str:
    return ",".join(f"{d}({v})" for d, v in pairs)


def _flatten_snb_items(items: list[dict[str, Any]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for it in items:
        sub = it.get("dimensionItems")
        if isinstance(sub, list) and sub:
            out.extend(_flatten_snb_items(sub))
        else:
            cid = str(it.get("id", "")).strip()
            name = sanitize_text(str(it.get("name", cid)))
            if cid:
                out.append((cid, name))
    return out


def parse_snb_csv(
    csv_text: str,
    *,
    cube_id: str,
    series_key: str,
    pairs: list[tuple[str, str]],
    frequency: str,
    title: str,
    unit: str | None,
    source_url: str,
    fetched_at: str,
) -> SeriesData:
    """Parse SNB semicolon CSV (stripping BOM + 2-line preamble) and normalize per-100 FX."""
    lines = csv_text.lstrip("\ufeff").splitlines()
    last_updated: str | None = None
    header_idx: int | None = None

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(('"PublishingDate"', "PublishingDate")):
            parts = next(csv.reader([stripped], delimiter=";"))
            if len(parts) >= 2:
                last_updated = parts[1].strip()
        if stripped.startswith(('"Date"', "Date;")):
            header_idx = i
            break

    if header_idx is None:
        raise CentralBankError(
            ErrorCode.NOT_FOUND,
            f"SNB cube {cube_id!r} returned no CSV header for {series_key!r}.",
        )

    # Detect per-100 FX currency codes (e.g. DKK100, NOK100) and normalize to per-1
    is_per_100 = any(_PER_100_RE.match(v) for _, v in pairs)
    divisor = 100.0 if is_per_100 else 1.0
    attrs: dict[str, str] = {"cube_id": cube_id}
    if is_per_100:
        attrs["raw_scale"] = "per_100"
        attrs["normalized_scale"] = "per_1"

    table_text = "\n".join(lines[header_idx:])
    reader = csv.DictReader(io.StringIO(table_text), delimiter=";")
    obs_list: list[Observation] = []
    for row in reader:
        if not row:
            continue
        raw_date = (row.get("Date") or "").strip()
        if not raw_date:
            continue
        period, dt = normalize_period(raw_date, frequency)
        raw_val = (row.get("Value") or "").strip()
        val: float | None
        if raw_val in ("", ".", "..", "NaN"):
            val = None
        else:
            try:
                val = round(float(raw_val) / divisor, 8) if is_per_100 else float(raw_val)
            except ValueError:
                val = None
        obs_list.append(Observation(period=period, date=dt, value=val, status=None))

    obs_list.sort(key=lambda o: (o.date, o.period))
    return SeriesData(
        series_id=f"snb:{cube_id}:{series_key}",
        provider="snb",
        dataset=cube_id,
        key=series_key,
        title=title,
        frequency=frequency,
        unit=unit,
        unit_multiplier=0,
        source_url=source_url,
        last_updated=last_updated,
        fetched_at=fetched_at,
        observations=tuple(obs_list),
        attributes=attrs,
    )


class SnbProvider:
    """Swiss National Bank Data Portal Cube API provider."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seed_by_id = {f"{s.dataset}:{s.key}": s for s in config.seed_series}

    @property
    def config(self) -> ProviderConfig:
        return self._config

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
        cubes = sorted({s.dataset for s in self._config.seed_series})
        return [
            DatasetInfo(
                provider=self._config.key,
                dataset_id=c,
                agency_id="SNB",
                name=f"SNB Data Portal cube {c}",
            )
            for c in cubes
        ]

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        url = f"{self._config.base_url.rstrip('/')}/{dataset_info.dataset_id}/dimensions/en"
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers={"Accept": "application/json"},
        )
        if resp.status_code == 404:
            raise CentralBankError(
                ErrorCode.NOT_FOUND, f"SNB cube not found: {dataset_info.dataset_id!r}."
            )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"SNB dimensions returned HTTP {resp.status_code}.",
            )
        payload = json.loads(resp.text())
        needle = code_filter.lower().strip() if code_filter else None
        dims: list[DimensionInfo] = []
        max_rem = 0
        for idx, dim in enumerate(payload.get("dimensions", []), start=1):
            all_codes = _flatten_snb_items(dim.get("dimensionItems", []))
            if needle:
                filtered = [
                    (c, n) for c, n in all_codes if needle in c.lower() or needle in n.lower()
                ]
            else:
                filtered = all_codes
            total = len(filtered)
            page = filtered[offset : offset + limit]
            if offset + limit < total:
                max_rem = max(max_rem, total - (offset + limit))
            dims.append(
                DimensionInfo(
                    dimension_id=str(dim.get("id", f"D{idx - 1}")),
                    position=idx,
                    name=sanitize_text(str(dim.get("name", ""))),
                    codelist_id=f"{dataset_info.dataset_id}_{dim.get('id', idx)}",
                    codes=tuple(page),
                    total_codes=total,
                )
            )
        return dims, max_rem

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        pairs = _parse_dim_key(series_id.key)
        url = f"{self._config.base_url.rstrip('/')}/{series_id.dataset}/data/csv/en"
        params = {"dimSel": _build_dim_sel(pairs), "fromDate": "1999-01"}
        headers: dict[str, str] = {}
        if if_modified_since:
            headers["If-Modified-Since"] = if_modified_since
        if etag:
            headers["If-None-Match"] = etag
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=headers or None,
            params=params,
        )
        if resp.status_code == 304:
            return (
                None,
                resp.headers.get("last-modified", if_modified_since),
                resp.headers.get("etag", etag),
            )
        if resp.status_code == 404:
            raise CentralBankError(ErrorCode.NOT_FOUND, f"SNB series not found: {series_id}.")
        if resp.status_code == 400:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT, f"Invalid SNB dimSel for {series_id}."
            )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"SNB returned HTTP {resp.status_code} for {series_id}.",
            )
        seed = self._seed_by_id.get(f"{series_id.dataset}:{series_id.key}")
        freq = seed.frequency if seed else "D"
        title = seed.title if seed else f"{series_id.dataset} {series_id.key}"
        unit = seed.unit if seed else None
        source_url = self._config.source_url_template.format(
            dataset=series_id.dataset, key=series_id.key
        )
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        parsed = parse_snb_csv(
            resp.text(),
            cube_id=series_id.dataset,
            series_key=series_id.key,
            pairs=pairs,
            frequency=freq,
            title=title,
            unit=unit,
            source_url=source_url,
            fetched_at=fetched_at,
        )
        return parsed, resp.headers.get("last-modified"), resp.headers.get("etag")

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
            "SNB does not support wildcard select(); pass exact 'D0=...' keys to get_series().",
        )
