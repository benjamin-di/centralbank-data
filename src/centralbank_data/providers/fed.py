"""US Federal Reserve Board, Data Download Program (keyless CSV packages).

One package holds several series side by side below six rows that describe them. A package is
addressed by a fixed hash; our dataset is the statistical release it belongs to (`H15`, `H6`).
"""

from __future__ import annotations

import csv
import datetime
import io
import math

from centralbank_data.cache import PARTIAL_HISTORY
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

_FULL = {"lastobs": "", "from": "01/01/1959"}
_RECENT = {"lastobs": "1000", "from": ""}


class FedProvider:
    """Board of Governors of the Federal Reserve System."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._transport = transport
        self._seeds = {f"{s.dataset}:{s.key}": s for s in config.seed_series}

    @property
    def config(self) -> ProviderConfig:
        return self._config

    def seed_hits(self) -> list[SearchHit]:
        return self._config.seed_hits()

    def list_dataflows(self) -> list[DatasetInfo]:
        return [
            DatasetInfo(self._config.key, dataset, "FRB", self._config.dataset_names[dataset])
            for dataset in self._config.dataset_aliases
        ]

    def _package(self, dataset: str, *extents: dict[str, str]) -> tuple[dict[str, list[str]], int]:
        """Return a package by row label, and which of `extents` could be had.

        The Fed prepares a table when it is first asked for and answers with an empty page until
        then, about a minute later. Shorter extents that others use are ready at once.
        """
        package = self._config.dataset_aliases.get(dataset)
        if package is None:
            raise CentralBankError(
                ErrorCode.NOT_FOUND,
                f"Unknown Federal Reserve release {dataset!r}; "
                f"available: {sorted(self._config.dataset_aliases)}.",
            )
        until = f"12/31/{datetime.datetime.now(datetime.UTC).year + 1}"
        for number, extent in enumerate(extents):
            resp = self._transport.get(
                self._config.base_url,
                provider=self._config.key,
                allowed_hosts=self._config.allowed_hosts,
                params={
                    "rel": dataset,
                    "series": package,
                    **extent,
                    "to": until if extent["from"] else "",
                    "filetype": "csv",
                    "label": "include",
                    "layout": "seriescolumn",
                },
            )
            table = {r[0].strip(): r[1:] for r in csv.reader(io.StringIO(resp.text())) if r}
            if resp.status_code == 200 and "Time Period" in table:
                return table, number
        raise CentralBankError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"The Federal Reserve returned no table for {dataset} (HTTP {resp.status_code}).",
        )

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        table, _ = self._package(dataset_info.dataset_id, _RECENT)
        names = map(sanitize_text, table.get("Series Description", []))
        codes = list(zip(table["Time Period"], names, strict=False))
        wanted = (code_filter or "").lower().strip()
        found = [c for c in codes if wanted in c[0].lower() or wanted in c[1].lower()]
        return [
            DimensionInfo(
                dimension_id="SERIES",
                position=1,
                name="Series code",
                codelist_id=f"FRB_{dataset_info.dataset_id}",
                codes=tuple(found[offset : offset + limit]),
                total_codes=len(found),
            )
        ], max(0, len(found) - offset - limit)

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        table, extent = self._package(series_id.dataset, _FULL, _RECENT)
        codes = table["Time Period"]
        if series_id.key not in codes:
            raise CentralBankError(
                ErrorCode.NOT_FOUND, f"{series_id.dataset} has no series {series_id.key!r}."
            )
        at = codes.index(series_id.key)

        def about(label: str) -> str:
            row = table.get(label, [])
            return row[at].strip() if at < len(row) else ""

        freq = series_id.key.rsplit(".", 1)[-1][:1].upper()
        observations = []
        for period, values in table.items():
            if not period[:4].isdigit():
                continue
            canonical, date = normalize_period(period, freq)
            try:
                value = float(values[at])
            except (ValueError, IndexError):  # "ND" is no data
                value = None
            observations.append(Observation(canonical, date, value))
        observations.sort(key=lambda o: o.date)
        try:
            power = math.log10(float(about("Multiplier:")))
        except ValueError:
            power = math.nan
        if not power.is_integer():
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"The Federal Reserve stated no readable multiplier for {series_id}.",
            )
        unit = about("Unit:")
        seed = self._seeds.get(f"{series_id.dataset}:{series_id.key}")
        series = SeriesData(
            series_id=str(series_id),
            provider=self._config.key,
            dataset=series_id.dataset,
            key=series_id.key,
            title=seed.title if seed else sanitize_text(about("Series Description")),
            frequency=freq,
            unit=about("Currency:")
            if unit == "Currency"
            else self._config.unit_code_map.get(unit, unit),
            unit_multiplier=int(power),
            source_url=self._config.source_url(series_id.dataset, series_id.key),
            last_updated=None,
            fetched_at=datetime.datetime.now(datetime.UTC).isoformat(),
            observations=tuple(observations),
            attributes=(
                {PARTIAL_HISTORY: "most recent 1000 observations only; the rest follows"}
                if extent
                else {}
            ),
        )
        return series, None, None  # every answer claims to have been modified just now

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
            "The Federal Reserve packages do not support wildcard select().",
        )
