"""Core frozen dataclasses, SeriesID validation, text sanitization, and date normalization."""

from __future__ import annotations

import calendar
import datetime
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.freshness import Freshness
from centralbank_data.units import unit_label

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PROVIDER_RE = re.compile(r"^[a-z0-9_]+$")
_ISO_DAY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_ISO_MONTH_RE = re.compile(r"^(\d{4})-M?(0[1-9]|1[0-2])$")
_ISO_WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$")
_ISO_QUARTER_RE = re.compile(r"^(\d{4})-Q([1-4])$")
_ISO_HALF_RE = re.compile(r"^(\d{4})-[SH]([1-2])$")
_ISO_YEAR_RE = re.compile(r"^(\d{4})$")
_BOE_DATE_RE = re.compile(r"^(\d{2})\s+([A-Za-z]{3})\s+(\d{4})$")
_DK_DATE_RE = re.compile(r"^(\d{4})M(\d{2})D(\d{2})$")

_MONTH_ABBR = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

VALID_FREQUENCIES = frozenset({"D", "B", "W", "M", "Q", "H", "S", "A", "E"})


def sanitize_text(value: str | None) -> str:
    """Strip ANSI escape sequences and control characters from provider-supplied strings."""
    if not value:
        return ""
    cleaned = _ANSI_RE.sub("", value)
    cleaned = _CTRL_RE.sub("", cleaned)
    return " ".join(cleaned.split()).strip()


def infer_frequency(period: str) -> str | None:
    """Infer a frequency from a canonical period; None for full dates (daily, weekly, irregular)."""
    text = period.strip()
    for pattern, freq in (
        (_ISO_MONTH_RE, "M"),
        (_ISO_QUARTER_RE, "Q"),
        (_ISO_WEEK_RE, "W"),
        (_ISO_HALF_RE, "S"),
        (_ISO_YEAR_RE, "A"),
    ):
        if pattern.match(text):
            return freq
    return None


def _period_for_day(day: datetime.date, freq: str) -> tuple[str, datetime.date]:
    """Convert a full date into the period its declared frequency covers."""
    if freq == "M":
        last = calendar.monthrange(day.year, day.month)[1]
        return f"{day.year:04d}-{day.month:02d}", day.replace(day=last)
    if freq == "Q":
        quarter = (day.month - 1) // 3 + 1
        last = calendar.monthrange(day.year, quarter * 3)[1]
        return f"{day.year:04d}-Q{quarter}", datetime.date(day.year, quarter * 3, last)
    if freq == "A":
        return f"{day.year:04d}", datetime.date(day.year, 12, 31)
    return day.isoformat(), day


def normalize_period(raw_period: str, frequency: str = "D") -> tuple[str, datetime.date]:
    """Normalize a provider period string into `(canonical_period, period_end_date)`."""
    text = raw_period.strip()
    freq = frequency.upper()

    if m := _ISO_DAY_RE.match(text):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return _period_for_day(datetime.date(y, mo, d), freq)

    if m := _BOE_DATE_RE.match(text):
        d = int(m.group(1))
        mo = _MONTH_ABBR.get(m.group(2).lower(), 0)
        y = int(m.group(3))
        if mo == 0:
            raise CentralBankError(
                ErrorCode.INTERNAL_ERROR, f"Unrecognized month in period: {raw_period!r}"
            )
        return _period_for_day(datetime.date(y, mo, d), freq)

    if m := _DK_DATE_RE.match(text):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        dt = datetime.date(y, mo, d)
        return dt.isoformat(), dt

    if m := _ISO_WEEK_RE.match(text):
        y, wk = int(m.group(1)), int(m.group(2))
        dt = datetime.date.fromisocalendar(y, wk, 7)
        return f"{y:04d}-W{wk:02d}", dt

    if m := _ISO_MONTH_RE.match(text):
        y, mo = int(m.group(1)), int(m.group(2))
        last = calendar.monthrange(y, mo)[1]
        return f"{y:04d}-{mo:02d}", datetime.date(y, mo, last)

    if m := _ISO_QUARTER_RE.match(text):
        y, q = int(m.group(1)), int(m.group(2))
        mo = q * 3
        last = calendar.monthrange(y, mo)[1]
        return f"{y:04d}-Q{q}", datetime.date(y, mo, last)

    if m := _ISO_HALF_RE.match(text):
        y, h = int(m.group(1)), int(m.group(2))
        mo = 6 if h == 1 else 12
        last = calendar.monthrange(y, mo)[1]
        return f"{y:04d}-S{h}", datetime.date(y, mo, last)

    if m := _ISO_YEAR_RE.match(text):
        y = int(m.group(1))
        return f"{y:04d}", datetime.date(y, 12, 31)

    raise CentralBankError(
        ErrorCode.INTERNAL_ERROR,
        f"Unsupported period format: {raw_period!r}",
    )


def parse_iso_date(value: str | datetime.date, *, field_name: str = "date") -> datetime.date:
    """Parse a user-supplied ISO YYYY-MM-DD date or raise invalid_argument."""
    if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
        return value
    if not isinstance(value, str):
        raise CentralBankError(
            ErrorCode.INVALID_ARGUMENT, f"{field_name} must be an ISO YYYY-MM-DD string."
        )
    text = value.strip()
    if not _ISO_DAY_RE.match(text):
        raise CentralBankError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid {field_name} {value!r}; expected ISO YYYY-MM-DD.",
        )
    try:
        return datetime.date.fromisoformat(text)
    except ValueError as exc:
        raise CentralBankError(
            ErrorCode.INVALID_ARGUMENT,
            f"Invalid calendar date for {field_name}: {value!r}.",
        ) from exc


# Publishers whose codes ignore case; one spelling keeps one cache entry and publishing cycle.
_UPPER_CASE_PROVIDERS = frozenset({"ons"})


@dataclass(frozen=True, slots=True)
class SeriesID:
    """Exact canonical series identifier `<provider>:<dataset>:<key>` (no wildcards)."""

    provider: str
    dataset: str
    key: str

    @classmethod
    def parse(cls, raw: str) -> SeriesID:
        if not isinstance(raw, str):
            raise CentralBankError(ErrorCode.INVALID_ARGUMENT, "series_id must be a string.")
        parts = raw.strip().split(":", 2)
        if len(parts) != 3:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid series_id {raw!r}; expected '<provider>:<dataset>:<key>'.",
            )
        provider, dataset, key = parts[0].lower(), parts[1].strip(), parts[2].strip()
        if provider in _UPPER_CASE_PROVIDERS:
            dataset, key = dataset.upper(), key.upper()
        if not _PROVIDER_RE.match(provider):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid provider in series_id {raw!r}.",
            )
        if not dataset or any(ch.isspace() for ch in dataset):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid dataset in series_id {raw!r}.",
            )
        if not key or any(ch.isspace() for ch in key):
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Invalid key in series_id {raw!r}.",
            )
        # Reject wildcards (empty dot segments, leading/trailing dot, '+' unions, '*')
        if "+" in key or "*" in key or key.startswith(".") or key.endswith(".") or ".." in key:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Wildcard series_id {raw!r} is not allowed in get_series(); use select().",
            )
        return cls(provider=provider, dataset=dataset, key=key)

    def __str__(self) -> str:
        return f"{self.provider}:{self.dataset}:{self.key}"


@dataclass(frozen=True, slots=True)
class Observation:
    """Single normalized time-series observation."""

    period: str
    date: datetime.date
    value: float | None
    status: str | None = None


@dataclass(frozen=True, slots=True)
class SeriesData:
    """Normalized time-series payload returned by SDK, CLI, and MCP.

    `stale` means the cached copy outlived its TTL and could not be refreshed. `freshness` judges
    the data itself: whether the newest non-missing observation (`latest_*`, of the full series
    rather than the requested window) is as recent as the publishing cycle implies.
    """

    series_id: str
    provider: str
    dataset: str
    key: str
    title: str
    frequency: str
    unit: str | None
    unit_multiplier: int
    source_url: str
    last_updated: str | None
    fetched_at: str
    observations: tuple[Observation, ...]
    stale: bool = False
    attributes: dict[str, str] = field(default_factory=dict)
    latest_period: str | None = None
    latest_date: datetime.date | None = None
    latest_value: float | None = None
    age_days: int | None = None
    freshness: Freshness = "unknown"

    @property
    def unit_label(self) -> str | None:
        """The unit and its scale in words, for example 'million pounds sterling'."""
        return unit_label(self.unit, self.unit_multiplier, self.title)

    def to_pandas(self) -> Any:
        """Convert observations to a pandas DataFrame (imports pandas lazily)."""
        try:
            import pandas as pd  # type: ignore[import-untyped]
        except ImportError as exc:  # pragma: no cover - optional runtime dependency
            raise ImportError(
                "pandas is required for SeriesData.to_pandas(); install pandas separately."
            ) from exc

        rows = [
            {
                "series_id": self.series_id,
                "period": obs.period,
                "date": obs.date,
                "value": obs.value,
                "status": obs.status,
            }
            for obs in self.observations
        ]
        return pd.DataFrame(rows, columns=["series_id", "period", "date", "value", "status"])


@dataclass(frozen=True, slots=True)
class DatasetInfo:
    """Metadata for a single dataflow / dataset."""

    provider: str
    dataset_id: str
    agency_id: str
    name: str
    version: str = ""
    structure_id: str = ""
    structure_agency: str = ""
    description: str = ""


@dataclass(frozen=True, slots=True)
class DimensionInfo:
    """Metadata for a dataset dimension and its allowed codes."""

    dimension_id: str
    position: int
    name: str
    codelist_id: str
    codes: tuple[tuple[str, str], ...]
    total_codes: int


@dataclass(frozen=True, slots=True)
class SearchHit:
    """Unified catalog search result."""

    kind: Literal["series", "dataset"]
    provider: str
    id: str
    title: str
    dataset: str
    frequency: str | None = None
    unit: str | None = None
    # Parts of the query this hit does not cover, so a near miss is never read as an answer.
    not_covered: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderStatus:
    """Health, catalog, and circuit-breaker status for one provider."""

    provider: str
    name: str
    protocol: str
    catalog_datasets: int
    seed_series: int
    catalog_synced_at: str | None
    breaker_open: bool
    breaker_retry_after_seconds: int | None
    canary_ok: bool | None = None
    canary_age_days: int | None = None
    canary_freshness: Freshness | None = None
    catalog_expired: bool = False


@dataclass(frozen=True, slots=True)
class IndicatorComparisonEntry:
    """Single provider's aligned value or per-provider error in a cross-bank comparison.

    `as_of_value` is None when the newest observation on or before the date is so old that the
    series had stopped being published; `latest_*` still reports what exists.
    """

    provider: str
    series_id: str
    ok: bool
    unit: str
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
    error: dict[str, Any] | None = None
    age_days: int | None = None
    freshness: Freshness | None = None
    history: str | None = None  # set when history is incomplete
    fallback: str | None = None


@dataclass(frozen=True, slots=True)
class IndicatorComparison:
    """Aligned cross-bank comparison for one canonical macro indicator.

    `not_covered` lists the requested countries and providers without a series, so an absent
    one is never mistaken for one that was not asked for.
    """

    indicator: str
    name: str
    unit: str
    description: str
    as_of: str
    step_fill: bool
    entries: tuple[IndicatorComparisonEntry, ...]
    compare_to: str | None = None
    not_covered: tuple[str, ...] = ()

    @property
    def status(self) -> Literal["complete", "partial", "failed"]:
        """Retrieval outcome, independent of coverage, cache age and date alignment."""
        successes = sum(row.ok for row in self.entries)
        if not successes:
            return "failed"
        return "complete" if successes == len(self.entries) else "partial"
