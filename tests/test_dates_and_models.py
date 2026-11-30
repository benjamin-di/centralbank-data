"""Unit tests for SeriesID validation, date normalization, text sanitization, and lazy pandas."""

from __future__ import annotations

import datetime

import pytest

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.models import (
    Observation,
    SeriesData,
    SeriesID,
    normalize_period,
    sanitize_text,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ecb:EXR:D.USD.EUR.SP00.A", ("ecb", "EXR", "D.USD.EUR.SP00.A")),
        ("ECB:FM:D.U2.EUR.4F.KR.DFR.LEV", ("ecb", "FM", "D.U2.EUR.4F.KR.DFR.LEV")),
        ("snb:snbgwdzid:D0=LZ", ("snb", "snbgwdzid", "D0=LZ")),
    ],
)
def test_series_id_parse_valid(raw: str, expected: tuple[str, str, str]) -> None:
    sid = SeriesID.parse(raw)
    assert (sid.provider, sid.dataset, sid.key) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "ecb:EXR:D..EUR.SP00.A",
        "ecb:EXR:D.USD+GBP.EUR.SP00.A",
        "nb:IR:B.KPRA.SD.",
        "ecb:EXR:.USD.EUR.SP00.A",
        "ecb:EXR:*",
        "ecb:EXR",
        "bad provider:EXR:KEY",
        "",
    ],
)
def test_series_id_rejects_wildcards_and_malformed(bad: str) -> None:
    with pytest.raises(CentralBankError) as exc_info:
        SeriesID.parse(bad)
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT


@pytest.mark.parametrize(
    ("raw", "freq", "exp_period", "exp_date"),
    [
        ("2026-11-30", "D", "2026-11-30", datetime.date(2026, 11, 30)),
        ("2026-11-26", "B", "2026-11-26", datetime.date(2026, 11, 26)),
        ("2026-W47", "W", "2026-W47", datetime.date(2026, 11, 22)),
        ("2026-10", "M", "2026-10", datetime.date(2026, 10, 31)),
        ("2026-02", "M", "2026-02", datetime.date(2026, 2, 28)),
        ("2026-Q2", "Q", "2026-Q2", datetime.date(2026, 6, 30)),
        ("2025-S2", "H", "2025-S2", datetime.date(2025, 12, 31)),
        ("2025-S1", "S", "2025-S1", datetime.date(2025, 6, 30)),
        ("2025", "A", "2025", datetime.date(2025, 12, 31)),
        ("30 Jun 2026", "M", "2026-06", datetime.date(2026, 6, 30)),
        ("30 Jun 2026", "D", "2026-06-30", datetime.date(2026, 6, 30)),
        ("2026M11D26", "D", "2026-11-26", datetime.date(2026, 11, 26)),
    ],
)
def test_normalize_period_all_frequencies(
    raw: str, freq: str, exp_period: str, exp_date: datetime.date
) -> None:
    period, dt = normalize_period(raw, freq)
    assert period == exp_period
    assert dt == exp_date


def test_sanitize_text_strips_ansi_and_control_chars() -> None:
    dirty = "\x1b[31mEuro\x00 Area\x07\x1b[0m   HICP\n\tInflation"
    assert sanitize_text(dirty) == "Euro Area HICP Inflation"


def test_to_pandas_lazy_import_when_missing() -> None:
    s = SeriesData(
        series_id="ecb:EXR:D.USD.EUR.SP00.A",
        provider="ecb",
        dataset="EXR",
        key="D.USD.EUR.SP00.A",
        title="EUR/USD",
        frequency="D",
        unit="USD",
        unit_multiplier=0,
        source_url="https://data.ecb.europa.eu/",
        last_updated=None,
        fetched_at="2026-11-30T00:00:00+00:00",
        observations=(Observation("2026-11-27", datetime.date(2026, 11, 27), 1.0957, "A"),),
    )
    # In the dev/mcp venv without pandas, to_pandas raises a clear ImportError
    with pytest.raises(ImportError, match="pandas is required"):
        s.to_pandas()
