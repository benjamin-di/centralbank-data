"""Live canary: every curated series is reachable, valued, and published on schedule.

Excluded from offline CI and run daily by .github/workflows/live.yml. A slow or unavailable
publisher is reported but tolerated within limits; a discontinued, renamed, or empty series fails.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import SeriesData
from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.service import CentralBankService
from centralbank_data.transport import Transport

_OUTAGE = {ErrorCode.PROVIDER_UNAVAILABLE, ErrorCode.RATE_LIMITED}


@pytest.mark.live
@pytest.mark.parametrize("provider", sorted(load_provider_configs()))
def test_live_curated_series_are_current(provider: str, tmp_path: Path) -> None:
    transport = Transport(patience=2.0)
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=[provider], transport=transport)
    seeds = load_provider_configs()[provider].seed_series
    try:
        results = svc.get_many([s.series_id(provider) for s in seeds], last_n=1)
    finally:
        transport.close()

    broken: list[str] = []
    unreachable: list[str] = []
    for sid, result in results.items():
        if isinstance(result, CentralBankError):
            (unreachable if result.code in _OUTAGE else broken).append(f"{sid}: {result.message}")
        elif isinstance(result, SeriesData) and result.freshness != "current":
            broken.append(
                f"{sid}: {result.freshness}, newest {result.latest_period} "
                f"({result.age_days} days old)"
            )
    assert not broken, "\n".join(broken)
    if unreachable:
        warnings.warn(f"{provider} unreachable: {len(unreachable)} of {len(seeds)}", stacklevel=1)
        assert len(unreachable) < len(seeds), "\n".join(unreachable)
