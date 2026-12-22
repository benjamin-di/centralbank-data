"""Data-currency classification: how old is the newest observation, and is that normal?

`SeriesData.stale` only says whether our cached copy outlived its TTL. It cannot reveal that
the publisher stopped updating a series, so freshness is judged from the newest non-missing
observation against the series' expected publishing cycle.
"""

from __future__ import annotations

import datetime
from typing import Literal

Freshness = Literal["current", "overdue", "inactive", "unknown"]

# Expected maximum age of the newest observation, measured from the END of its period.
DEFAULT_MAX_AGE_DAYS: dict[str, int] = {
    "D": 14,
    "B": 14,
    "W": 28,
    "M": 75,
    "Q": 200,
    "H": 320,
    "S": 320,
    "A": 550,
}
_INACTIVE_MULTIPLE = 4
_INACTIVE_MIN_DAYS = 180


def default_max_age_days(frequency: str) -> int | None:
    """Return the default publishing-cycle allowance, or None for event/irregular series."""
    return DEFAULT_MAX_AGE_DAYS.get(frequency.upper())


def inactive_after_days(max_age_days: int) -> int:
    """Age beyond which a series is treated as no longer published."""
    return max(_INACTIVE_MIN_DAYS, _INACTIVE_MULTIPLE * max_age_days)


def classify_freshness(
    latest: datetime.date | None,
    today: datetime.date,
    max_age_days: int | None,
) -> tuple[int | None, Freshness]:
    """Return `(age_days, freshness)` for the newest non-missing observation date."""
    if latest is None:
        return None, "unknown"
    age = max(0, (today - latest).days)
    if max_age_days is None:
        return age, "unknown"
    if age <= max_age_days:
        return age, "current"
    if age <= inactive_after_days(max_age_days):
        return age, "overdue"
    return age, "inactive"
