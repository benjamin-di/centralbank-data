"""Sveriges Riksbank SWEA v1 and SWESTR v1 REST JSON provider."""

from __future__ import annotations

import datetime
import json
import os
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


class RiksbankProvider:
    """Sveriges Riksbank provider covering both /swea/v1/ and /swestr/v1/."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seed_by_id = {f"{s.dataset}:{s.key}": s for s in config.seed_series}

    @property
    def config(self) -> ProviderConfig:
        return self._config

    def _auth_headers(self) -> dict[str, str]:
        hdrs = {"Accept": "application/json"}
        api_key = os.environ.get("RIKSBANK_API_KEY", "").strip()
        if api_key:
            hdrs["Ocp-Apim-Subscription-Key"] = api_key
        return hdrs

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
        return [
            DatasetInfo(
                provider=self._config.key,
                dataset_id="SWEA",
                agency_id="RIKSBANK",
                name="Sveriges Riksbank SWEA Interest & Exchange Rates",
            ),
            DatasetInfo(
                provider=self._config.key,
                dataset_id="SWESTR",
                agency_id="RIKSBANK",
                name="Swedish krona Short Term Rate (SWESTR)",
            ),
        ]

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        if dataset_info.dataset_id.upper() == "SWESTR":
            codes = [("SWESTR", "Swedish krona Short Term Rate")]
        else:
            url = f"{self._config.base_url.rstrip('/')}/swea/v1/Series"
            resp = self._transport.get(
                url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                headers=self._auth_headers(),
            )
            if resp.status_code != 200:
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"Riksbank SWEA /Series returned HTTP {resp.status_code}.",
                )
            raw_list: list[dict[str, Any]] = json.loads(resp.text())
            codes = [
                (
                    str(item.get("seriesId", "")),
                    sanitize_text(str(item.get("shortDescription") or item.get("seriesId", ""))),
                )
                for item in raw_list
                if item.get("seriesId")
            ]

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
                dimension_id="SERIES_ID",
                position=1,
                name="Riksbank Series ID",
                codelist_id=f"RIKSBANK_{dataset_info.dataset_id}",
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
        ds = series_id.dataset.upper()
        base = self._config.base_url.rstrip("/")
        if ds == "SWESTR":
            url = f"{base}/swestr/v1/all/{series_id.key}"
            params = {"fromDate": "2021-09-01"}
            val_field = "rate"
        elif ds == "SWEA":
            url = f"{base}/swea/v1/Observations/{series_id.key}/2000-01-01"
            params = {}
            val_field = "value"
        else:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Unknown Riksbank dataset {series_id.dataset!r}; use 'SWEA' or 'SWESTR'.",
            )

        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=self._auth_headers(),
            params=params,
        )
        if resp.status_code in (204, 404):
            raise CentralBankError(ErrorCode.NOT_FOUND, f"Riksbank series not found: {series_id}.")
        if resp.status_code == 400:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT, f"Invalid Riksbank series key: {series_id}."
            )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Riksbank returned HTTP {resp.status_code} for {series_id}.",
            )

        rows: list[dict[str, Any]] = json.loads(resp.text())
        seed = self._seed_by_id.get(f"{ds}:{series_id.key}")
        freq = seed.frequency if seed else "B"
        title = seed.title if seed else f"Riksbank {series_id.key}"
        unit = seed.unit if seed else "PCPA"

        obs_list: list[Observation] = []
        for item in rows:
            raw_dt = str(item.get("date", "")).strip()
            if not raw_dt:
                continue
            period, dt = normalize_period(raw_dt, freq)
            raw_v = item.get(val_field)
            val = float(raw_v) if raw_v is not None else None
            obs_list.append(Observation(period=period, date=dt, value=val, status=None))
        obs_list.sort(key=lambda o: (o.date, o.period))

        source_url = self._config.source_url_template.format(dataset=ds, key=series_id.key)
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        return (
            SeriesData(
                series_id=f"riksbank:{ds}:{series_id.key}",
                provider="riksbank",
                dataset=ds,
                key=series_id.key,
                title=title,
                frequency=freq,
                unit=unit,
                unit_multiplier=0,
                source_url=source_url,
                last_updated=None,
                fetched_at=fetched_at,
                observations=tuple(obs_list),
            ),
            resp.headers.get("last-modified"),
            resp.headers.get("etag"),
        )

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
            "Riksbank does not support wildcard select(); call get_series() with exact series IDs.",
        )
