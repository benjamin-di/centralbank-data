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
    keywords: str = ""
    # Where the publisher keeps the series, when that cannot be derived from the key.
    path: str = ""
    # The figure people mean by the bare name; it wins ties against its own components.
    headline: bool = False
    # Words searched instead of the title, when the title also names a part or its context:
    # "food including alcohol" is not an alcohol series, "in US dollars" not an American one.
    match: str = ""
    # Power of ten the publisher states only in its prose, such as "in sterling millions".
    multiplier: int = 0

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
    fallback_host: str = ""
    structure_format: str = "xml21"
    min_interval_seconds: float | None = None
    unit_code_map: dict[str, str] = field(default_factory=dict)
    seed_series: tuple[SeedSeriesDef, ...] = field(default_factory=tuple)
    # Per-request timeout; None uses the transport default.
    timeout_seconds: float | None = None
    connect_timeout_seconds: float | None = None
    # How a keyless CSV spells its dimensions: "" (has a key column), "plain", or "interleaved"
    # (each code column is followed by its label column).
    key_layout: str = ""
    # Extra query parameters for a retry when the full response exceeds the byte cap.
    compact_params: dict[str, str] = field(default_factory=dict)
    # Dataset-specific human-readable pages; other datasets use source_url_template.
    source_urls: dict[str, str] = field(default_factory=dict)
    # Short dataset names for publishers whose own identifiers need an agency and a structure.
    dataset_aliases: dict[str, str] = field(default_factory=dict)
    # Names of those datasets, for a publisher whose full catalog is not listed.
    dataset_names: dict[str, str] = field(default_factory=dict)
    # Power of ten per `dataset:unit` where the publisher's own multiplier is wrong.
    unit_multipliers: dict[str, int] = field(default_factory=dict)
    # Datasets asked for with every attribute, although `data_format_params` leaves them out.
    complete_datasets: frozenset[str] = frozenset()
    # How much of a data structure to ask for; some keep code lists below their concepts.
    structure_references: str = "children"
    # Status the publisher sends for a dataset or key that does not exist, besides 400 and 404.
    bad_key_status: int = 400
    # Catalog entries to leave out, such as frozen copies of earlier editions.
    hidden_datasets: str = ""
    # False when the publisher sends a meaningless Last-Modified date.
    trust_last_modified: bool = True
    # True when dataset names span many countries (dimensions hold the country code).
    multi_country: bool = False
    # True when describe_dataset paginates live upstream instead of caching the full schema.
    live_paginated_schema: bool = False
    # True when the provider honors conditional HTTP 304 (If-Modified-Since / If-None-Match).
    supports_conditional_304: bool = False
    # True when slow series of one dataset can be refreshed together in a '+' batch.
    batch_revalidation: bool = False

    def source_url(self, dataset: str, key: str) -> str:
        """Return the page a person can open to verify this series."""
        template = self.source_urls.get(dataset, self.source_url_template)
        return template.format(dataset=dataset, key=key)

    def seed_hits(self) -> list[SearchHit]:
        """Return every curated series as a search hit."""
        return [
            SearchHit(
                kind="series",
                provider=self.key,
                id=s.series_id(self.key),
                title=s.title,
                dataset=s.dataset,
                frequency=s.frequency,
                unit=s.unit,
            )
            for s in self.seed_series
        ]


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
