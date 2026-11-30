"""ECB Data Portal provider backed by SdmxEngine and ecb.toml."""

from __future__ import annotations

import datetime

from centralbank_data.models import DatasetInfo, DimensionInfo, SearchHit, SeriesData, SeriesID
from centralbank_data.providers.base import ProviderConfig
from centralbank_data.providers.sdmx_engine import SdmxEngine
from centralbank_data.transport import Transport


class EcbProvider:
    """European Central Bank (ECB Data Portal) SDMX 2.1 provider."""

    def __init__(self, config: ProviderConfig, transport: Transport) -> None:
        self._config = config
        self._engine = SdmxEngine(config, transport)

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
        return self._engine.list_dataflows()

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]:
        return self._engine.describe_dataset(
            dataset_info,
            code_filter=code_filter,
            limit=limit,
            offset=offset,
        )

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        return self._engine.fetch_series(series_id, if_modified_since=if_modified_since, etag=etag)

    def fetch_series_union(
        self,
        dataset: str,
        union_key: str,
    ) -> tuple[dict[str, SeriesData], str | None, str | None]:
        return self._engine.fetch_series_union(dataset, union_key)

    def select_series(
        self,
        dataset: str,
        key_pattern: str,
        *,
        start: datetime.date | None = None,
        end: datetime.date | None = None,
        last_n: int | None = None,
    ) -> list[SeriesData]:
        return self._engine.select_series(
            dataset,
            key_pattern,
            start=start,
            end=end,
            last_n=last_n,
        )
