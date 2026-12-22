"""UK Office for National Statistics time series (keyless JSON on api.beta.ons.gov.uk).

ONS names a series by a four-character code (CDID) inside a source dataset, and publishes its
monthly, quarterly and annual values in one document. Our key adds the frequency: `MM23:D7G7.M`.
The same code can live on in a dataset ONS has abandoned, so the dataset is never guessed.
"""

from __future__ import annotations

import datetime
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
from centralbank_data.transport import HttpResponse, Transport

_KEY_RE = re.compile(r"([A-Z0-9]{2,10})\.([MQA])")
_PATH_RE = re.compile(r"/[a-z0-9/]+/timeseries/([a-z0-9]+)/([a-z0-9]+)")
_LISTS = {"M": "months", "Q": "quarters", "A": "years"}
_PERIODS = {
    "M": re.compile(r"\d{4}-\d{2}"),
    "Q": re.compile(r"\d{4}-Q[1-4]"),
    "A": re.compile(r"\d{4}"),
}
_MONTHS = {
    name: number
    for number, name in enumerate(
        ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1
    )
}
# (prefix, unit) as ONS writes them -> (unit, power of ten). Anything else is passed on as it is.
_UNITS = {
    ("", "%"): ("PC", 0),
    ("£", "m"): ("GBP", 6),
    ("£", "bn"): ("GBP", 9),
    ("£", ""): ("GBP", 0),
    ("", "000's"): ("COUNT", 3),
    ("", "Index, base year = 100"): ("INDEX", 0),
}
_DATASETS = {
    "DRSI": "Great Britain retail sales index",
    "LMS": "UK labour market statistics (employment, unemployment, earnings, vacancies)",
    "MGDP": "UK monthly GDP",
    "MM23": "UK consumer price inflation (CPI, CPIH, RPI)",
    "MRET": "UK trade in goods and services",
    "PNBP": "UK balance of payments",
    "POP": "UK population estimates",
    "PRDY": "UK labour productivity",
    "PUSF": "UK public sector finances (government debt and borrowing)",
    "QNA": "UK quarterly national accounts (GDP and components)",
    "UKEA": "UK economic accounts (sector accounts, household saving)",
}


def _iso_period(raw: str) -> str:
    """Turn ONS's '2026 SEP' into '2026-09'; quarters and years are understood as they are."""
    year, _, rest = raw.strip().partition(" ")
    if rest.upper() in _MONTHS:
        return f"{year}-{_MONTHS[rest.upper()]:02d}"
    return f"{year}-{rest}" if rest else year


def _records(raw: Any) -> list[dict[str, Any]]:
    """Return the JSON objects of a list, whatever ONS put there."""
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _number(raw: Any) -> float | None:
    try:
        return float(str(raw).replace(",", ""))
    except ValueError:
        return None


class OnsProvider:
    """UK Office for National Statistics."""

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
        return [
            DatasetInfo(
                provider=self._config.key,
                dataset_id=dataset_id,
                agency_id="ONS",
                name=name,
                description="Describe with a code filter to search every series in this dataset.",
            )
            for dataset_id, name in _DATASETS.items()
        ]

    def _get(self, path: str, params: dict[str, str]) -> HttpResponse:
        return self._transport.get(
            f"{self._config.base_url.rstrip('/')}/{path}",
            provider=self._config.key,
            allowed_hosts=self._config.allowed_hosts,
            headers=dict(self._config.headers),
            params=params,
        )

    def _json(self, resp: HttpResponse, what: str) -> dict[str, Any]:
        if resp.status_code != 200:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE, f"ONS returned HTTP {resp.status_code} for {what}."
            )
        try:
            payload = json.loads(resp.text())
        except ValueError as exc:
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE, f"ONS returned unreadable JSON for {what}."
            ) from exc
        if not isinstance(payload, dict):
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE, f"ONS returned an unexpected answer for {what}."
            )
        return payload

    def _search(self, **params: str) -> dict[str, Any]:
        resp = self._get("search", {"content_type": "timeseries", **params})
        return self._json(resp, "a series search")

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        dataset = dataset_info.dataset_id
        params = {"dataset_ids": dataset, "limit": str(limit), "offset": str(offset)}
        if code_filter and code_filter.strip():
            params["q"] = code_filter.strip()
        found = self._search(**params)
        codes = tuple(
            (str(i.get("cdid", "")).upper(), sanitize_text(str(i.get("title", ""))))
            for i in _records(found.get("items"))
        )
        count = found.get("count")
        total = count if isinstance(count, int) else offset + len(codes)
        return [
            DimensionInfo(
                dimension_id="CDID",
                position=1,
                name="Series code; add .M, .Q or .A for monthly, quarterly or annual values",
                codelist_id=f"ONS_{dataset}",
                codes=codes,
                total_codes=total,
            )
        ], max(0, total - offset - limit)

    def _path(self, dataset: str, cdid: str) -> str:
        """Find where ONS keeps this series: its address contains a topic we cannot derive."""
        for item in _records(self._search(cdids=cdid, limit="50").get("items")):
            path = str(item.get("uri", "")).lower()
            match = _PATH_RE.fullmatch(path)
            if match and match.groups() == (cdid.lower(), dataset.lower()):
                return path
        raise CentralBankError(
            ErrorCode.NOT_FOUND, f"ONS has no time series {cdid!r} in dataset {dataset!r}."
        )

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        match = _KEY_RE.fullmatch(series_id.key.upper())
        if match is None or not series_id.dataset.isalnum():
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"ONS series look like 'ons:MM23:D7G7.M' (dataset, code, then M, Q or A); "
                f"got {str(series_id)!r}.",
            )
        cdid, freq = match.groups()
        seed = self._seed_by_id.get(f"{series_id.dataset.upper()}:{cdid}.{freq}")
        path = seed.path if seed and seed.path else self._path(series_id.dataset, cdid)
        resp = self._get("data", {"uri": path})
        if resp.status_code == 404:
            raise CentralBankError(ErrorCode.NOT_FOUND, f"Series not found: {series_id}.")
        payload = self._json(resp, str(series_id))
        about = payload.get("description")
        about = about if isinstance(about, dict) else {}
        stated = (str(about.get("datasetId", "")).upper(), str(about.get("cdid", "")).upper())
        if stated != (series_id.dataset.upper(), cdid):
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE, f"ONS answered {series_id} with another series."
            )
        rows = _records(payload.get(_LISTS[freq]))
        if not rows:
            available = [f"{cdid}.{f}" for f, name in _LISTS.items() if payload.get(name)]
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"ONS does not publish {series_id} at this frequency; available: {available}.",
            )
        dated = []
        for row in rows:
            stated_period = _iso_period(str(row.get("date", "")))
            if not _PERIODS[freq].fullmatch(stated_period):
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"ONS returned an unexpected period {row.get('date')!r} for {series_id}.",
                )
            period, date = normalize_period(stated_period, freq)
            dated.append((date, Observation(period, date, _number(row.get("value"))), row))
        dated.sort(key=lambda entry: entry[0])
        observations = [observation for _, observation, _ in dated]

        raw_unit = (
            str(about.get("preUnit") or "").strip(),
            str(about.get("unit") or "").strip(),
        )
        unit, multiplier = _UNITS.get(raw_unit, ("".join(raw_unit) or None, 0))
        attributes = {}
        last = dated[-1][2]
        if last.get("label") and last["label"] != last.get("date"):
            attributes["period_note"] = (
                f"Three-month averages filed under the middle month: {observations[-1].period} "
                f"covers {sanitize_text(str(last['label']))}."
            )
        if about.get("nextRelease"):
            attributes["next_release"] = sanitize_text(str(about["nextRelease"]))
        series = SeriesData(
            series_id=str(series_id),
            provider=self._config.key,
            dataset=series_id.dataset,
            key=series_id.key,
            title=seed.title if seed else sanitize_text(str(about.get("title") or cdid)),
            frequency=freq,
            unit=seed.unit if seed and seed.unit else unit,
            unit_multiplier=multiplier,
            source_url=f"https://www.ons.gov.uk{path}",
            last_updated=str(about.get("releaseDate") or "") or None,
            fetched_at=datetime.datetime.now(datetime.UTC).isoformat(),
            observations=tuple(observations),
            attributes=attributes,
        )
        return series, resp.headers.get("last-modified"), resp.headers.get("etag")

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
            "ONS does not support wildcard select(); describe the dataset to find exact codes.",
        )
