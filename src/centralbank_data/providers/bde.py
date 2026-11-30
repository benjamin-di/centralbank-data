"""Banco de España (BdE) BIEST CSV provider (ISO-8859-15, Spanish date parser)."""

from __future__ import annotations

import csv
import datetime
import io
import re
import threading
import time
from collections import OrderedDict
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

_SPANISH_MONTHS: dict[str, int] = {
    "ENE": 1,
    "FEB": 2,
    "MAR": 3,
    "ABR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AGO": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DIC": 12,
}

_FREQ_MAP: dict[str, str] = {
    "DIARIA": "D",
    "SEMANAL": "W",
    "MENSUAL": "M",
    "TRIMESTRAL": "Q",
    "SEMESTRAL": "S",
    "ANUAL": "A",
}

_MISSING_TOKENS = frozenset({"", "_", "...", "NaN", "-", ".."})
_STOP_MARKERS = frozenset({"FUENTE", "NOTAS"})
_DAILY_RE = re.compile(r"^(\d{1,2})\s+([A-Z]{3})\s+(\d{4})$")
_MONTH_YEAR_RE = re.compile(r"^([A-Z]{3})\s+(\d{4})$")
_YEAR_RE = re.compile(r"^(\d{4})$")


def parse_bde_date(raw_date: str, frequency: str) -> tuple[str, datetime.date] | None:
    """Parse a Spanish-month BdE BIEST date string guided by the series FRECUENCIA."""
    text = raw_date.strip().upper()
    if not text:
        return None
    freq = frequency.upper()

    m_day = _DAILY_RE.match(text)
    if m_day:
        day_i = int(m_day.group(1))
        mon_i = _SPANISH_MONTHS.get(m_day.group(2))
        yr_i = int(m_day.group(3))
        if mon_i is None:
            return None
        iso = f"{yr_i:04d}-{mon_i:02d}-{day_i:02d}"
        return normalize_period(iso, "D")

    m_my = _MONTH_YEAR_RE.match(text)
    if m_my:
        mon_i = _SPANISH_MONTHS.get(m_my.group(1))
        yr_i = int(m_my.group(2))
        if mon_i is None:
            return None
        if freq == "Q":
            q = ((mon_i - 1) // 3) + 1
            return normalize_period(f"{yr_i:04d}-Q{q}", "Q")
        if freq == "S":
            h = 1 if mon_i <= 6 else 2
            return normalize_period(f"{yr_i:04d}-S{h}", "S")
        return normalize_period(f"{yr_i:04d}-{mon_i:02d}", "M")

    m_yr = _YEAR_RE.match(text)
    if m_yr:
        return normalize_period(m_yr.group(1), "A")

    return None


def _parse_bde_table_rows(raw_bytes: bytes) -> list[list[str]]:
    text = raw_bytes.decode("iso-8859-15", errors="replace")
    return list(csv.reader(io.StringIO(text)))


def parse_bde_csv_series(
    raw_bytes: bytes,
    *,
    series_id: SeriesID,
    curated_title: str | None,
    source_url: str,
    last_updated: str | None,
    fetched_at: str,
) -> SeriesData:
    """Extract one series column from a Banco de España ISO-8859-15 BIEST CSV table."""
    rows = _parse_bde_table_rows(raw_bytes)
    if len(rows) < 6:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"BdE CSV table {series_id.dataset!r} has fewer than 6 header rows.",
        )

    codes_row = [c.strip() for c in rows[0]]
    col_idx: int | None = None
    target_upper = series_id.key.strip().upper()
    for i in range(1, len(codes_row)):
        if codes_row[i].upper() == target_upper:
            col_idx = i
            break
    if col_idx is None:
        raise CentralBankError(
            ErrorCode.NOT_FOUND,
            f"Series {series_id.key!r} not found in BdE table {series_id.dataset!r}.",
        )

    desc_row = rows[3] if len(rows) > 3 else []
    unit_row = rows[4] if len(rows) > 4 else []
    freq_row = rows[5] if len(rows) > 5 else []

    raw_desc = desc_row[col_idx].strip() if col_idx < len(desc_row) else series_id.key
    raw_unit = unit_row[col_idx].strip() if col_idx < len(unit_row) else ""
    raw_freq = freq_row[col_idx].strip().upper() if col_idx < len(freq_row) else "DIARIA"
    freq = _FREQ_MAP.get(raw_freq, "D")
    title = curated_title or sanitize_text(raw_desc) or series_id.key
    unit = sanitize_text(raw_unit) if raw_unit else None

    observations: list[Observation] = []
    for row in rows[6:]:
        if not row:
            continue
        first_cell = row[0].strip().upper()
        if first_cell in _STOP_MARKERS:
            break
        parsed_dt = parse_bde_date(first_cell, freq)
        if parsed_dt is None:
            continue
        period, dt = parsed_dt
        raw_val = row[col_idx].strip() if col_idx < len(row) else ""
        if raw_val in _MISSING_TOKENS:
            continue
        try:
            val = float(raw_val.replace(",", "."))
        except ValueError:
            continue
        observations.append(Observation(period=period, date=dt, value=val))

    observations.sort(key=lambda o: (o.date, o.period))
    return SeriesData(
        series_id=str(series_id),
        provider=series_id.provider,
        dataset=series_id.dataset.lower(),
        key=series_id.key,
        title=title,
        frequency=freq,
        unit=unit,
        unit_multiplier=0,
        source_url=source_url,
        last_updated=last_updated,
        fetched_at=fetched_at,
        observations=tuple(observations),
    )


_MAX_TABLE_CACHE = 4
_TABLE_CACHE_TTL_SECONDS = 60.0


class BdeProvider:
    """Banco de España BIEST CSV provider (ISO-8859-15 tables + catalogo_ti.csv)."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seed_by_id = {f"{s.dataset.lower()}:{s.key.upper()}": s for s in config.seed_series}
        self._table_meta_lock = threading.Lock()
        self._table_locks: dict[str, threading.Lock] = {}
        self._table_cache: OrderedDict[str, tuple[float, bytes, str | None]] = OrderedDict()

    def _get_table_lock(self, ds_lower: str) -> threading.Lock:
        with self._table_meta_lock:
            lock = self._table_locks.get(ds_lower)
            if lock is None:
                lock = threading.Lock()
                self._table_locks[ds_lower] = lock
            return lock

    def _fetch_table_bytes(
        self,
        ds_lower: str,
        *,
        if_modified_since: str | None = None,
    ) -> tuple[bytes | None, str | None]:
        """Coalesce concurrent fetches of the same BdE CSV table (60s TTL, max 4 tables)."""
        lock = self._get_table_lock(ds_lower)
        with lock:
            now = time.monotonic()
            with self._table_meta_lock:
                cached = self._table_cache.get(ds_lower)
                if cached is not None and (now - cached[0]) <= _TABLE_CACHE_TTL_SECONDS:
                    self._table_cache.move_to_end(ds_lower)
                    return cached[1], cached[2]

            url = f"{self._config.base_url.rstrip('/')}/{ds_lower}.csv"
            headers: dict[str, Any] = {"Accept": "text/csv"}
            if if_modified_since:
                headers["If-Modified-Since"] = if_modified_since

            resp = self._transport.get(
                url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                headers=headers,
                allow_redirects=False,
            )
            if resp.status_code == 304:
                return None, resp.headers.get("last-modified", if_modified_since)
            if resp.status_code in (302, 404):
                raise CentralBankError(ErrorCode.NOT_FOUND, f"BdE table not found: {ds_lower!r}.")
            if resp.status_code != 200:
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"BdE table {ds_lower}.csv returned HTTP {resp.status_code}.",
                )
            last_mod = resp.headers.get("last-modified")
            with self._table_meta_lock:
                self._table_cache[ds_lower] = (time.monotonic(), resp.body, last_mod)
                self._table_cache.move_to_end(ds_lower)
                while len(self._table_cache) > _MAX_TABLE_CACHE:
                    self._table_cache.popitem(last=False)
            return resp.body, last_mod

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
        """Build dataset list from BdE's official catalogo_ti.csv (grouped by lowercased table)."""
        url = f"{self._config.base_url.rstrip('/')}/catalogo_ti.csv"
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers={"Accept": "text/csv"},
        )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"BdE catalogo_ti.csv returned HTTP {resp.status_code}.",
            )
        rows = _parse_bde_table_rows(resp.body)
        tables: dict[str, list[str]] = {}
        for row in rows[1:]:
            if len(row) < 5:
                continue
            fname = row[3].strip().lower()
            if not fname.endswith(".csv"):
                continue
            ds_id = fname.removesuffix(".csv")
            desc = sanitize_text(row[4].strip())
            tables.setdefault(ds_id, []).append(desc)

        datasets: list[DatasetInfo] = []
        for ds_id, descs in sorted(tables.items()):
            sample = "; ".join(descs[:2])
            datasets.append(
                DatasetInfo(
                    provider=self._config.key,
                    dataset_id=ds_id,
                    agency_id="BDE",
                    name=f"Banco de España table {ds_id} ({len(descs)} series)",
                    description=sample[:300],
                )
            )
        return datasets

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        """Parse header rows of a BdE CSV table to list its series codes and descriptions."""
        ds_lower = dataset_info.dataset_id.strip().lower()
        url = f"{self._config.base_url.rstrip('/')}/{ds_lower}.csv"
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers={"Accept": "text/csv"},
            allow_redirects=False,
        )
        if resp.status_code in (302, 404):
            raise CentralBankError(
                ErrorCode.NOT_FOUND, f"BdE table not found: {dataset_info.dataset_id!r}."
            )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"BdE table {ds_lower}.csv returned HTTP {resp.status_code}.",
            )

        rows = _parse_bde_table_rows(resp.body)
        if len(rows) < 4:
            return [], 0
        codes_row = rows[0]
        desc_row = rows[3]
        codes: list[tuple[str, str]] = []
        for i in range(1, len(codes_row)):
            code = codes_row[i].strip()
            if not code:
                continue
            seed = self._seed_by_id.get(f"{ds_lower}:{code.upper()}")
            raw_desc = desc_row[i].strip() if i < len(desc_row) else code
            label = seed.title if seed else sanitize_text(raw_desc)
            codes.append((code, label))

        if code_filter:
            needle = code_filter.lower().strip()
            filtered = [(c, n) for c, n in codes if needle in c.lower() or needle in n.lower()]
        else:
            filtered = codes
        total = len(filtered)
        page = filtered[offset : offset + limit]
        remaining = max(0, total - (offset + limit))
        return [
            DimensionInfo(
                dimension_id="SERIES_CODE",
                position=1,
                name=f"BdE Series Code ({ds_lower})",
                codelist_id=f"BDE_{ds_lower.upper()}",
                codes=tuple(page),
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
        """Fetch full multi-decade history from a lowercased BdE BIEST CSV table."""
        ds_lower = series_id.dataset.strip().lower()
        if not re.fullmatch(r"[a-z0-9_]+", ds_lower):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid BdE table name {series_id.dataset!r} (expected e.g. 'ti_1_3').",
            )
        raw_body, last_mod = self._fetch_table_bytes(ds_lower, if_modified_since=if_modified_since)
        if raw_body is None:
            return None, last_mod, etag

        seed = self._seed_by_id.get(f"{ds_lower}:{series_id.key.upper()}")
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        source_url = self._config.source_url_template.format(dataset=ds_lower, key=series_id.key)
        series = parse_bde_csv_series(
            raw_body,
            series_id=series_id,
            curated_title=seed.title if seed else None,
            source_url=source_url,
            last_updated=last_mod,
            fetched_at=fetched_at,
        )
        return series, last_mod, None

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
            "Wildcard select() is not supported for BdE; pass exact 'bde:<table>:<series_code>' to get_series().",
        )
