"""Open Pydantic output schemas (extra='allow') for the MCP tool surface."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class OpenModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class ProviderItem(OpenModel):
    provider: str
    name: str
    protocol: str
    catalog_datasets: int
    seed_series: int
    catalog_synced_at: str | None = None
    breaker_open: bool = False
    breaker_retry_after_seconds: int | None = None
    canary_ok: bool | None = None
    canary_age_days: int | None = None
    canary_freshness: str | None = None
    catalog_expired: bool | None = None


class ProvidersOutput(OpenModel):
    providers: list[ProviderItem]
    supervisory: dict[str, Any] | None = None


class SearchHitItem(OpenModel):
    kind: Literal["series", "dataset"]
    provider: str
    id: str
    dataset: str
    title: str
    frequency: str | None = None
    unit: str | None = None
    unit_multiplier: int | None = None
    unit_label: str | None = None
    latest_period: str | None = None
    latest_value: float | None = None
    fetched_at: str | None = None
    stale: bool | None = None
    age_days: int | None = None
    freshness: str | None = None
    latest_error: str | None = None
    not_covered: list[str] | None = None


class SearchOutput(OpenModel):
    query: str
    count: int
    hits: list[SearchHitItem]
    hint: str | None = None


class DimensionCodeItem(OpenModel):
    code: str
    label: str


class DimensionItem(OpenModel):
    dimension_id: str
    position: int
    name: str
    codelist_id: str
    total_codes: int
    codes: list[DimensionCodeItem]


class DescribeDatasetOutput(OpenModel):
    provider: str
    dataset_id: str
    name: str
    structure_id: str
    dimensions: list[DimensionItem]
    next_cursor: str | None = None


class ObservationConcise(OpenModel):
    period: str
    value: float | None = None
    status: str | None = None


class SeriesResultItem(OpenModel):
    series_id: str
    ok: bool
    title: str | None = None
    frequency: str | None = None
    unit: str | None = None
    unit_multiplier: int | None = None
    unit_label: str | None = None
    source_url: str | None = None
    fetched_at: str | None = None
    last_updated: str | None = None
    stale: bool | None = None
    latest_period: str | None = None
    latest_value: float | None = None
    age_days: int | None = None
    freshness: str | None = None
    returned: int = 0
    available: int = 0
    truncated: bool = False
    truncation_hint: str | None = None
    attributes: dict[str, str] | None = None
    observations: list[ObservationConcise] = []
    error: dict[str, Any] | None = None


class GetSeriesOutput(OpenModel):
    response_format: Literal["concise", "detailed"]
    total_returned: int
    series: list[SeriesResultItem]


class CompareEntryItem(OpenModel):
    provider: str
    series_id: str
    ok: bool
    unit: str
    unit_label: str | None = None
    notes: str = ""
    country: str | None = None
    frequency: str | None = None
    as_of_period: str | None = None
    as_of_value: float | None = None
    compare_to_period: str | None = None
    compare_to_value: float | None = None
    change: float | None = None
    latest_period: str | None = None
    latest_value: float | None = None
    fetched_at: str | None = None
    stale: bool | None = None
    age_days: int | None = None
    freshness: str | None = None
    history: str | None = None
    fallback: str | None = None
    error: dict[str, Any] | None = None


class CompareIndicatorsOutput(OpenModel):
    status: Literal["complete", "partial"]
    indicator: str
    name: str
    unit: str
    description: str
    as_of: str
    compare_to: str | None = None
    step_fill: bool
    entries: list[CompareEntryItem]
    not_covered: list[str] | None = None


class BankHitItem(OpenModel):
    bank_id: int
    canonical_lei: str
    name: str
    country: str
    nsa: str | None = None
    kind: str
    historical_leis: list[str] = []


class SearchBanksOutput(OpenModel):
    query: str
    count: int
    banks: list[BankHitItem]


class BankMetricItem(OpenModel):
    dataset: Literal["transparency", "eba_stress_test"]
    exercise: str
    item_code: str
    template: str
    category: str
    label: str
    unit: str
    prev_items: list[str] = []


class ListBankMetricsOutput(OpenModel):
    dataset: Literal["transparency", "eba_stress_test"]
    count: int
    metrics: list[BankMetricItem]


class GetBankFactsOutput(OpenModel):
    dataset: Literal["transparency", "eba_stress_test", "ssm_stress_test"]
    exercise: str | None = None
    synced: bool
    returned: int
    truncated: bool
    notes: str | None = None
    npl_ratio_formula: str | None = None
    banks: dict[str, dict[str, Any]] | None = None
    metrics: dict[str, dict[str, Any]] | None = None
    rows: list[dict[str, Any]] = []
