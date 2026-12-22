"""Bank of England Statistical Interactive Database (IADB) CSV provider."""

from __future__ import annotations

import csv
import datetime
import io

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


def parse_boe_iadb_csv(
    csv_text: str,
    *,
    expected_code: str,
    frequency: str,
    fallback_title: str,
    fallback_unit: str | None,
    source_url: str,
    fetched_at: str,
    multiplier: int = 0,
    curated: bool = False,
) -> SeriesData:
    """Parse BoE IADB `CSVF=TT` output (SERIES,DESCRIPTION preamble + tabular observations)."""
    lines = csv_text.lstrip("\ufeff").splitlines()
    titles: dict[str, str] = {}
    data_start_idx: int | None = None

    idx = 0
    # Optional SERIES,DESCRIPTION preamble from CSVF=TT
    if idx < len(lines) and lines[idx].strip().upper().startswith("SERIES,DESCRIPTION"):
        idx += 1
        while idx < len(lines):
            raw = lines[idx].strip()
            idx += 1
            if not raw:
                break
            meta_row = next(csv.reader([raw]))
            if len(meta_row) >= 2:
                titles[meta_row[0].strip().upper()] = sanitize_text(meta_row[1])

    # Find DATE,... header row
    while idx < len(lines):
        if lines[idx].strip().upper().startswith("DATE,"):
            data_start_idx = idx
            break
        idx += 1

    if data_start_idx is None:
        raise CentralBankError(
            ErrorCode.NOT_FOUND,
            f"Bank of England IADB returned no observation table for {expected_code!r}.",
        )

    table_text = "\n".join(lines[data_start_idx:])
    reader = csv.DictReader(io.StringIO(table_text))
    code_upper = expected_code.upper()
    obs_list: list[Observation] = []

    for row in reader:
        if not row:
            continue
        raw_date = (row.get("DATE") or row.get("Date") or "").strip()
        if not raw_date:
            continue
        # Match column case-insensitively
        raw_val: str | None = None
        for k, v in row.items():
            if k and k.strip().upper() == code_upper:
                raw_val = v.strip() if v is not None else ""
                break
        if raw_val is None:
            continue
        period, dt = normalize_period(raw_date, frequency)
        val: float | None
        if raw_val in ("", ".", "..", "NaN"):
            val = None
        else:
            try:
                val = float(raw_val)
            except ValueError:
                val = None
        obs_list.append(Observation(period=period, date=dt, value=val, status=None))

    obs_list.sort(key=lambda o: (o.date, o.period))
    title = (fallback_title if curated else titles.get(code_upper)) or fallback_title
    return SeriesData(
        series_id=f"boe:IADB:{expected_code}",
        provider="boe",
        dataset="IADB",
        key=expected_code,
        title=title,
        frequency=frequency,
        unit=fallback_unit,
        unit_multiplier=multiplier,
        source_url=source_url,
        last_updated=None,
        fetched_at=fetched_at,
        observations=tuple(obs_list),
    )


def _frequency_from_code(code: str) -> str:
    """IADB codes carry their frequency in the third character (IUD…=daily, LPM…=monthly)."""
    letter = code[2:3].upper()
    return letter if letter in {"D", "W", "M", "Q", "A"} else "D"


class BoeProvider:
    """Bank of England Statistical Interactive Database (IADB) provider."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seed_by_key = {s.key.upper(): s for s in config.seed_series}

    @property
    def config(self) -> ProviderConfig:
        return self._config

    def seed_hits(self) -> list[SearchHit]:
        return self._config.seed_hits()

    def list_dataflows(self) -> list[DatasetInfo]:
        return [
            DatasetInfo(
                provider=self._config.key,
                dataset_id="IADB",
                agency_id="BOE",
                name="Bank of England Statistical Interactive Database (IADB)",
                description=(
                    "Curated BoE IADB series (no upstream search API; "
                    "use cb_search_series or pass exact 7-character IADB codes)."
                ),
            )
        ]

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        all_codes = [(s.key, s.title) for s in self._config.seed_series]
        if code_filter:
            needle = code_filter.lower().strip()
            filtered = [(c, t) for c, t in all_codes if needle in c.lower() or needle in t.lower()]
        else:
            filtered = all_codes
        total = len(filtered)
        page = filtered[offset : offset + limit]
        remaining = max(0, total - (offset + limit))
        return [
            DimensionInfo(
                dimension_id="SERIES_CODE",
                position=1,
                name="IADB Series Code",
                codelist_id="BOE_IADB_SEED",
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
        if series_id.dataset.upper() != "IADB":
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Unknown Bank of England dataset {series_id.dataset!r}; use 'IADB'.",
            )
        today_str = datetime.datetime.now(datetime.UTC).strftime("%d/%b/%Y")
        params = {
            "csv.x": "yes",
            "Datefrom": "01/Jan/1999",
            "Dateto": today_str,
            "SeriesCodes": series_id.key,
            "CSVF": "TT",
            "UsingCodes": "Y",
            "VPD": "Y",
            "VFD": "N",
        }
        resp = self._transport.get(
            self._config.base_url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=dict(self._config.headers),
            params=params,
            allow_redirects=False,
        )
        # BoE redirects invalid series codes via 302 -> ErrorPage.asp
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("location", "")
            if "errorpage" in location.lower():
                raise CentralBankError(
                    ErrorCode.NOT_FOUND,
                    f"Bank of England IADB series not found: {series_id.key!r}.",
                )
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Unexpected BoE redirect ({resp.status_code}) for {series_id}.",
            )
        if resp.status_code == 404:
            raise CentralBankError(ErrorCode.NOT_FOUND, f"Series not found: {series_id}.")
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"BoE IADB returned HTTP {resp.status_code} for {series_id}.",
            )
        ct = resp.headers.get("content-type", "").lower()
        if "text/html" in ct:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Bank of England IADB returned HTML error page for {series_id.key!r}.",
            )

        seed = self._seed_by_key.get(series_id.key.upper())
        freq = seed.frequency if seed else _frequency_from_code(series_id.key)
        fallback_title = seed.title if seed else series_id.key
        fallback_unit = seed.unit if seed else None
        source_url = self._config.source_url(
            dataset=series_id.dataset,
            key=series_id.key,
        )
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        parsed = parse_boe_iadb_csv(
            resp.text(),
            expected_code=series_id.key,
            frequency=freq,
            fallback_title=fallback_title,
            fallback_unit=fallback_unit,
            source_url=source_url,
            fetched_at=fetched_at,
            multiplier=seed.multiplier if seed else 0,
            curated=seed is not None,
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
            "Bank of England IADB does not support wildcard select(); call get_series() with exact codes.",
        )
