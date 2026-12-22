"""OECD quirks that would otherwise give wrong data, and units in words."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.service import CentralBankService
from centralbank_data.transport import Transport
from centralbank_data.units import unit_label

HEAD = (
    "DATAFLOW,REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,ADJUSTMENT,TRANSFORMATION,"
    "TIME_PERIOD,OBS_VALUE,OBS_STATUS,UNIT_MULT\n"
)


def _service(tmp_path: Path, seen: list[httpx.Request]) -> CentralBankService:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        areas, *rest = request.url.path.rsplit("/", 1)[-1].split(".")
        rows = "".join(
            f"x,{a},{','.join(rest)},2026-1{n},{n}.5,A,0\n"
            for a in areas.split("+")
            for n in (0, 1)
        )
        headers = {"last-modified": "2023-11-08"}
        return httpx.Response(200, content=(HEAD + rows).encode(), headers=headers, request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _s: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return CentralBankService(cache_dir=tmp_path, enabled_providers=["oecd"], transport=transport)


def test_trade_is_in_billions_whatever_the_rows_say(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    svc = _service(tmp_path, seen)
    ids = [f"oecd:KEI:{a}.M.EX.USD._T.Y._Z" for a in ("USA", "CHN")]
    for series in (*svc.get_many(ids).values(), svc.get_series("oecd:KEI:JPN.M.IM.USD._T.Y._Z")):
        assert not isinstance(series, CentralBankError)
        assert (series.unit, series.unit_multiplier) == ("USD", 9)
        assert series.unit_label == "billion US dollars"
    share = svc.get_series("oecd:KEI:USA.M.UNEMP.PT_LF._T.Y._Z")
    assert (share.unit, share.unit_multiplier) == ("PC_ACT", 0)


def test_the_constant_last_modified_date_is_ignored(tmp_path: Path) -> None:
    """Sent back, it could make the publisher answer "not modified" for ever."""
    seen: list[httpx.Request] = []
    svc = _service(tmp_path, seen)
    for _ in range(2):
        series = svc.get_series("oecd:KEI:USA.M.UNEMP.PT_LF._T.Y._Z", refresh=True)
        assert series.last_updated is None
    assert all("if-modified-since" not in r.headers for r in seen)


def test_short_names_full_references_and_unknown_datasets(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    svc = _service(tmp_path, seen)
    svc.get_series("oecd:KEI:USA.M.UNEMP.PT_LF._T.Y._Z")
    svc.get_series("oecd:OECD.SDD.NAD,DSD_X@DF_X,1.1:USA.M.UNEMP.PT_LF._T.Y._Z")
    assert "/data/OECD.SDD.STES,DSD_KEI@DF_KEI,/USA." in seen[0].url.path
    assert "/data/OECD.SDD.NAD,DSD_X@DF_X,1.1/USA." in seen[1].url.path
    with pytest.raises(CentralBankError) as err:
        svc.get_series("oecd:NOPE:USA.M.UNEMP.PT_LF._T.Y._Z")
    assert err.value.code == ErrorCode.NOT_FOUND and "KEI" in err.value.message
    assert len(seen) == 2


@pytest.mark.parametrize(
    ("unit", "multiplier", "title", "words"),
    [
        ("PCPA", 0, "", "percent per year"),
        ("PCCH", 0, "UK CPI inflation (YoY)", "percent change on a year earlier"),
        ("PCCH", 0, "HICP inflation (annual rate of change)", "percent change on a year earlier"),
        ("PCCH", 0, "GDP (QoQ)", "percent change on the previous period"),
        ("PCCH", 0, "GDP (MoM)", "percent change on the previous period"),
        ("GBP", 6, "UK exports", "million pounds sterling"),
        ("CHF", 0, "EUR/CHF reference rate", "CHF per EUR"),
        ("XYZ", 0, "", "XYZ"),
        ("XYZ", 2, "", "10^2 XYZ"),
        (None, 0, "", None),
    ],
)
def test_units_in_words(unit: str | None, multiplier: int, title: str, words: str | None) -> None:
    assert unit_label(unit, multiplier, title) == words


def test_every_curated_unit_reads_as_words() -> None:
    codes = {
        s.series_id(k): unit_label(s.unit, 0, s.title)
        for k, config in load_provider_configs().items()
        for s in config.seed_series
    }
    bare = {i: w for i, w in codes.items() if w is None or (w.isupper() and " " not in w)}
    assert not bare
