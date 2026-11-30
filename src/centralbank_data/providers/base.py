"""Provider protocol and TOML definition dataclasses."""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Protocol

from centralbank_data.models import DatasetInfo, DimensionInfo, SearchHit, SeriesData, SeriesID


@dataclass(frozen=True, slots=True)
class SeedSeriesDef:
    """Curated seed series entry declared in provider_definitions/<key>.toml."""

    dataset: str
    key: str
    title: str
    frequency: str
    max_age_days: int
    unit: str | None = None

    def series_id(self, provider: str) -> str:
        return f"{provider}:{self.dataset}:{self.key}"


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    """Loaded TOML configuration for one central bank provider."""

    key: str
    name: str
    protocol: str
    base_url: str
    allowed_hosts: frozenset[str]
    dataflow_path: str
    dsd_path_template: str
    data_path_template: str
    data_format_params: dict[str, str]
    headers: dict[str, str]
    delimiter: str
    has_key_col: bool
    column_map: dict[str, tuple[str, ...]]
    missing_tokens: frozenset[str]
    lazy_catalog: bool
    canary_series_id: str
    source_url_template: str
    structure_format: str = "xml21"
    min_interval_seconds: float | None = None
    unit_code_map: dict[str, str] = field(default_factory=dict)
    seed_series: tuple[SeedSeriesDef, ...] = field(default_factory=tuple)


class Provider(Protocol):
    """Protocol implemented by every central bank data provider."""

    @property
    def config(self) -> ProviderConfig: ...

    def seed_hits(self) -> list[SearchHit]: ...

    def list_dataflows(self) -> list[DatasetInfo]: ...

    def describe_dataset(
        self,
        dataset_info: DatasetInfo,
        *,
        code_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[DimensionInfo], int]: ...

    def fetch_series(
        self,
        series_id: SeriesID,
        *,
        if_modified_since: str | None = None,
        etag: str | None = None,
    ) -> tuple[SeriesData | None, str | None, str | None]:
        """Fetch full series; returns `(None, last_mod, etag)` on HTTP 304 Not Modified."""
        ...

    def select_series(
        self,
        dataset: str,
        key_pattern: str,
        *,
        start: datetime.date | None = None,
        end: datetime.date | None = None,
        last_n: int | None = None,
    ) -> list[SeriesData]: ...
