"""Live ECB staleness canary across all 28 curated seed series (excluded from offline CI)."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.service import CentralBankService


@pytest.mark.live
def test_live_ecb_all_seed_series_fresh(tmp_path: Path) -> None:
    cfg = load_provider_configs()["ecb"]
    svc = CentralBankService(cache_dir=tmp_path)
    today = datetime.datetime.now(datetime.UTC).date()
    try:
        count, _ = svc.sync_catalog("ecb")
        assert count >= 150

        ds, dims, _ = svc.describe_dataset("ecb:EXR", code_filter="USD")
        assert ds.structure_id
        assert any(c == "USD" for d in dims for c, _ in d.codes)

        for seed in cfg.seed_series:
            sid = seed.series_id("ecb")
            series = svc.get_series(sid, last_n=3)
            assert series.observations, f"Empty live series: {sid}"
            latest = series.observations[-1]
            age_days = (today - latest.date).days
            assert age_days <= seed.max_age_days, (
                f"Stale seed {sid}: latest={latest.period} ({age_days}d > {seed.max_age_days}d)"
            )
    finally:
        svc.close()


@pytest.mark.live
def test_live_phase2_providers_canary(tmp_path: Path) -> None:
    configs = load_provider_configs()
    svc = CentralBankService(cache_dir=tmp_path)
    today = datetime.datetime.now(datetime.UTC).date()
    try:
        for key in ("boe", "bis", "bbk", "nb", "estat", "nbb"):
            cfg = configs[key]
            seed = cfg.seed_series[0]
            sid = seed.series_id(key)
            series = svc.get_series(sid, last_n=3)
            non_null = [o for o in series.observations if o.value is not None]
            assert non_null, f"Empty live series: {sid}"
            age_days = (today - non_null[-1].date).days
            assert age_days <= seed.max_age_days, (
                f"Stale {sid}: latest={non_null[-1].period} ({age_days}d > {seed.max_age_days}d)"
            )
        cmp = svc.compare_indicators("policy_rate", providers=["ecb", "boe", "bis", "nb"])
        assert all(e.ok for e in cmp.entries), f"Compare failed: {cmp.entries}"
    finally:
        svc.close()


@pytest.mark.live
def test_live_phase3_sovereigns_canary(tmp_path: Path) -> None:
    configs = load_provider_configs()
    svc = CentralBankService(cache_dir=tmp_path)
    today = datetime.datetime.now(datetime.UTC).date()
    try:
        for key in ("snb", "riksbank", "nationalbanken"):
            cfg = configs[key]
            for seed in cfg.seed_series:
                sid = seed.series_id(key)
                series = svc.get_series(sid, last_n=3)
                non_null = [o for o in series.observations if o.value is not None]
                assert non_null, f"Empty live series: {sid}"
                age_days = (today - non_null[-1].date).days
                assert age_days <= seed.max_age_days, (
                    f"Stale {sid}: latest={non_null[-1].period} ({age_days}d > {seed.max_age_days}d)"
                )
        cmp = svc.compare_indicators("policy_rate")
        assert all(e.ok for e in cmp.entries), (
            f"Full 7-bank policy_rate compare failed: {cmp.entries}"
        )
    finally:
        svc.close()
