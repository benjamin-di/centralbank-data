"""Danmarks Nationalbank StatBank v1 REST provider (`DN*` tables on api.statbank.dk)."""

from __future__ import annotations

import csv
import datetime
import io
import json
import math
from dataclasses import replace
from typing import Any

from centralbank_data.cache import PARTIAL_HISTORY
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import (
    DatasetInfo,
    DimensionInfo,
    Observation,
    SearchHit,
    SeriesData,
    SeriesID,
    infer_frequency,
    normalize_period,
    sanitize_text,
)
from centralbank_data.providers.base import ProviderConfig, SeedSeriesDef
from centralbank_data.transport import ConnectionTimeout, HttpResponse, Transport


def _parse_statbank_key(key: str) -> list[tuple[str, str]]:
    """Parse `INSTRUMENT=ODKNAA,LAND=DK,OPGOER=E` into variable selections."""
    pairs: list[tuple[str, str]] = []
    for part in key.split(","):
        part = part.strip()
        if "=" not in part:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid Danmarks Nationalbank key {key!r}; expected 'VAR=VAL,...'.",
            )
        var, val = part.split("=", 1)
        pairs.append((var.strip(), val.strip()))
    return pairs


def parse_statbank_csv(
    csv_text: str,
    *,
    table: str,
    series_key: str,
    frequency: str,
    title: str,
    unit: str | None,
    source_url: str,
    fetched_at: str,
) -> SeriesData:
    """Parse StatBank v1 semicolon CSV (with `TID` column like `2026M11D26` and `INDHOLD` value)."""
    stripped = csv_text.lstrip("\ufeff").strip()
    if not stripped:
        raise CentralBankError(
            ErrorCode.NOT_FOUND,
            f"StatBank returned empty CSV for {table}:{series_key}.",
        )
    reader = csv.DictReader(io.StringIO(stripped), delimiter=";")
    obs_list: list[Observation] = []
    for row in reader:
        if not row:
            continue
        raw_tid = (row.get("TID") or row.get("Tid") or "").strip()
        if not raw_tid:
            continue
        period, dt = normalize_period(raw_tid, frequency)
        raw_val = (row.get("INDHOLD") or row.get("CONTENT") or "").strip()
        val: float | None
        if raw_val in ("", ".", "..", "NaN"):
            val = None
        else:
            try:
                val = float(raw_val.replace(",", "."))
            except ValueError:
                val = None
        obs_list.append(Observation(period=period, date=dt, value=val, status=None))
    obs_list.sort(key=lambda o: (o.date, o.period))
    if obs_list:
        frequency = infer_frequency(obs_list[-1].period) or frequency
    return SeriesData(
        series_id=f"nationalbanken:{table}:{series_key}",
        provider="nationalbanken",
        dataset=table,
        key=series_key,
        title=title,
        frequency=frequency,
        unit=unit,
        unit_multiplier=0,
        source_url=source_url,
        last_updated=None,
        fetched_at=fetched_at,
        observations=tuple(obs_list),
    )


_FULL_DAILY = "(-n+7500)"
_RECENT_DAILY = "(-n+500)"


class NationalbankenProvider:
    """Danmarks Nationalbank provider using Statistics Denmark StatBank API v1 (`DN*` tables)."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seed_by_id = {f"{s.dataset}:{s.key}": s for s in config.seed_series}

    @property
    def config(self) -> ProviderConfig:
        return self._config

    def seed_hits(self) -> list[SearchHit]:
        return self._config.seed_hits()

    def list_dataflows(self) -> list[DatasetInfo]:
        url = f"{self._config.base_url.rstrip('/')}/tables"
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            params={"lang": "en", "format": "JSON"},
        )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"StatBank /tables returned HTTP {resp.status_code}.",
            )
        raw_tables: list[dict[str, Any]] = json.loads(resp.text())
        out = [
            DatasetInfo(
                provider=self._config.key,
                dataset_id=str(t["id"]),
                agency_id="NATIONALBANKEN",
                name=sanitize_text(str(t.get("text", t["id"]))),
            )
            for t in raw_tables
            if str(t.get("id", "")).upper().startswith("DN")
        ]
        out.sort(key=lambda d: d.dataset_id)
        return out

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        url = f"{self._config.base_url.rstrip('/')}/tableinfo/{dataset_info.dataset_id}"
        resp = self._transport.get(
            url,
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            params={"lang": "en", "format": "JSON"},
        )
        if resp.status_code == 404:
            raise CentralBankError(
                ErrorCode.NOT_FOUND, f"StatBank table not found: {dataset_info.dataset_id!r}."
            )
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"StatBank /tableinfo returned HTTP {resp.status_code}.",
            )
        payload = json.loads(resp.text())
        needle = code_filter.lower().strip() if code_filter else None
        dims: list[DimensionInfo] = []
        max_rem = 0
        for idx, var in enumerate(payload.get("variables", []), start=1):
            all_codes = [
                (str(v.get("id", "")), sanitize_text(str(v.get("text", ""))))
                for v in var.get("values", [])
                if v.get("id") is not None
            ]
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
                    dimension_id=str(var.get("id", f"V{idx}")),
                    position=idx,
                    name=sanitize_text(str(var.get("text", ""))),
                    codelist_id=f"{dataset_info.dataset_id}_{var.get('id', idx)}",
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
        seed = self._seed_by_id.get(f"{series_id.dataset}:{series_id.key}")
        freq = seed.frequency if seed else ("D" if series_id.dataset.upper().endswith("D") else "M")
        pairs = _parse_statbank_key(series_id.key)
        variables: list[dict[str, object]] = [{"code": k, "values": [v]} for k, v in pairs]
        # Tid=["*"] times out on daily tables, and the 7,500 observations back to about 1997 take
        # 20-40 s. Interactive callers get two years at once; the background refresher, which can
        # wait, loads the rest, and the service keeps it.
        windows: tuple[str | None, ...] = (None,)
        if not any(k.lower() == "tid" for k, _ in pairs):
            if freq != "D":
                windows = ("*",)
            elif self._transport.is_patient:
                windows = (_FULL_DAILY, _RECENT_DAILY)
            else:
                windows = (_RECENT_DAILY,)

        def _query(window: str | None) -> HttpResponse:
            time_filter = [] if window is None else [{"code": "Tid", "values": [window]}]
            return self._transport.post(
                f"{self._config.base_url.rstrip('/')}/data",
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                json_body={
                    "table": series_id.dataset,
                    "format": "CSV",
                    "lang": "en",
                    "valuePresentation": "Code",
                    "variables": [*variables, *time_filter],
                },
            )

        for window in windows:
            try:
                resp = _query(window)
                break
            except CentralBankError as exc:
                if exc.code != ErrorCode.PROVIDER_UNAVAILABLE:
                    raise
                # A smaller query helps a slow server only once connected.
                if window == _FULL_DAILY and not isinstance(exc, ConnectionTimeout):
                    continue
                if not seed or not seed.path:
                    raise
                return self._rate_changes(seed), None, None
        if resp.status_code == 400:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"StatBank rejected variable selection for {series_id}.",
            )
        if resp.status_code == 404:
            raise CentralBankError(ErrorCode.NOT_FOUND, f"StatBank table not found: {series_id}.")
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"StatBank returned HTTP {resp.status_code} for {series_id}.",
            )

        title = seed.title if seed else f"Danmarks Nationalbank {series_id.dataset}"
        unit = seed.unit if seed else None
        source_url = self._config.source_url(dataset=series_id.dataset, key=series_id.key)
        fetched_at = datetime.datetime.now(datetime.UTC).isoformat()
        parsed = parse_statbank_csv(
            resp.text(),
            table=series_id.dataset,
            series_key=series_id.key,
            frequency=freq,
            title=title,
            unit=unit,
            source_url=source_url,
            fetched_at=fetched_at,
        )
        if window == _RECENT_DAILY:
            parsed = replace(
                parsed, attributes={PARTIAL_HISTORY: "most recent 500 observations only"}
            )
        return parsed, resp.headers.get("last-modified"), resp.headers.get("etag")

    def _rate_changes(self, seed: SeedSeriesDef) -> SeriesData:
        """Read the central bank's official rate chart, which lists effective dates only."""
        host = self._config.fallback_host
        url = f"https://{host}/api/interestrates?lang=en"
        response = self._transport.get(
            url, provider="nationalbanken-rates", allowed_hosts=frozenset({host})
        )
        try:
            if response.status_code != 200:
                raise ValueError
            observations = {}
            for item in json.loads(response.body)["rates"]:
                if item["rateCode"]["code"] != seed.path:
                    continue
                day = datetime.datetime.fromisoformat(item["date"]).date()
                value = item["rate"]
                if (
                    type(value) not in (int, float)
                    or not math.isfinite(value)
                    or day in observations
                ):
                    raise ValueError
                observations[day] = Observation(day.isoformat(), day, float(value))
            now = datetime.datetime.now(datetime.UTC)
            if not 0 <= (now.date() - max(observations)).days <= seed.max_age_days:
                raise ValueError
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE, "No current official rate history available."
            ) from exc
        return SeriesData(
            series_id=seed.series_id(self._config.key),
            provider=self._config.key,
            dataset=seed.dataset,
            key=seed.key,
            frequency=seed.frequency,
            title=seed.title,
            unit=seed.unit,
            unit_multiplier=0,
            source_url=url,
            last_updated=None,
            fetched_at=now.isoformat(),
            observations=tuple(observations[d] for d in sorted(observations)),
            attributes={
                "fallback": "Danmarks Nationalbank official rates",
                PARTIAL_HISTORY: "official rate change dates only",
            },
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
            "Danmarks Nationalbank does not support wildcard select(); pass exact 'VAR=VAL,...' keys to get_series().",
        )
