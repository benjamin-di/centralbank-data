"""Data currency, failure handling, and the rule that a healthy database is never deleted."""

from __future__ import annotations

import asyncio
import csv
import datetime
import json
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client

from centralbank_data import __version__
from centralbank_data.cache import CacheStore
from centralbank_data.cli.main import main
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.freshness import classify_freshness, default_max_age_days
from centralbank_data.indicators import CANONICAL_INDICATORS
from centralbank_data.mcp.server import create_mcp_server
from centralbank_data.models import (
    DatasetInfo,
    Observation,
    SeriesData,
    SeriesID,
    normalize_period,
)
from centralbank_data.providers.boe import _frequency_from_code
from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.revalidator import MAX_BATCH, BackgroundRevalidator, default_canonical_series
from centralbank_data.service import CentralBankService
from centralbank_data.sqlite_support import discard_if_damaged
from centralbank_data.supervisory.manifest import load_supervisory_units
from centralbank_data.supervisory.store import (
    SupervisoryStore,
    rebuild_institutions_fts,
    upsert_institution,
)
from centralbank_data.transport import DEFAULT_USER_AGENT, Transport, quick_fail

DAY = datetime.date
NOW = datetime.datetime(2026, 12, 22, 9, 0, tzinfo=datetime.UTC)


def _csv(key: str, rows: list[tuple[str, str]]) -> bytes:
    freq = key.split(".")[1]
    body = "".join(f"{key},{freq},{period},{value}\n" for period, value in rows)
    return f"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n{body}".encode()


def _service(
    tmp_path: Path,
    handler: Any,
    providers: list[str],
    clock: Any = lambda: NOW,
) -> CentralBankService:
    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _s: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return CentralBankService(
        cache_dir=tmp_path, enabled_providers=providers, transport=transport, clock=clock
    )


# --- Freshness ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("latest", "frequency", "expected"),
    [
        (DAY(2026, 12, 18), "D", "current"),
        (DAY(2026, 12, 1), "D", "overdue"),
        (DAY(2025, 7, 31), "D", "inactive"),
        (DAY(2026, 11, 30), "M", "current"),
        (DAY(2026, 8, 31), "M", "overdue"),
        (DAY(2025, 12, 31), "M", "inactive"),
        (DAY(2026, 6, 30), "Q", "current"),
        (DAY(2025, 12, 31), "A", "current"),
        (DAY(2026, 12, 31), "M", "current"),  # period still running
        (DAY(2020, 1, 1), "E", "unknown"),
        (None, "D", "unknown"),
    ],
)
def test_freshness_follows_the_publishing_cycle(
    latest: datetime.date | None, frequency: str, expected: str
) -> None:
    age, freshness = classify_freshness(latest, NOW.date(), default_max_age_days(frequency))
    assert freshness == expected
    assert age is None if latest is None else age is not None and age >= 0


def test_discontinued_series_is_flagged_on_every_surface(tmp_path: Path) -> None:
    """Regression: SNB stopped a table in July 2025 and 0.378% was still served as current."""
    key = "FM.D.U2.EUR.4F.KR.DFR.LEV"

    def handler(request: httpx.Request) -> httpx.Response:
        body = _csv(key, [("2025-07-30", "0.38"), ("2025-07-31", "0.378"), ("2025-08-01", "")])
        return httpx.Response(200, content=body, request=request)

    svc = _service(tmp_path, handler, ["ecb"])
    sid = "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"
    for _ in ("from upstream", "from cache"):
        series = svc.get_series(sid, last_n=1)
        assert series.stale is False
        assert (series.freshness, series.age_days) == ("inactive", 509)
        # The newest valued observation, although the window holds only a blank
        assert (series.latest_period, series.latest_value) == ("2025-07-31", 0.378)

    entry = svc.compare_indicators("policy_rate").entries[0]
    assert entry.ok and entry.freshness == "inactive"
    assert entry.as_of_value is None and entry.latest_value == 0.378
    # The same value was valid when it was published
    past = svc.compare_indicators("policy_rate", as_of="2025-08-05").entries[0]
    assert past.as_of_value == 0.378

    status = svc.status(check=True)[0]
    assert status.canary_ok is False

    async def run() -> None:
        async with Client(create_mcp_server(service=svc)) as client:
            got = await client.call_tool("cb_get_series", {"series_ids": [sid], "last_n": 1})
            assert got.structured_content["series"][0]["freshness"] == "inactive"
            assert "INACTIVE" in got.content[0].text
            cmp = await client.call_tool("cb_compare_indicators", {"indicator": "policy_rate"})
            assert "no value for 2026-12-22" in cmp.content[0].text

    asyncio.run(run())


def test_a_window_ending_in_the_past_is_not_called_inactive(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=_csv("EXR.D.USD.EUR.SP00.A", [("2010-01-04", "1.44")]), request=request
        )

    svc = _service(tmp_path, handler, ["ecb"])
    found = svc.select("ecb", "EXR", "D..EUR.SP00.A", start="2010-01-01", end="2010-01-05")
    assert found[0].freshness == "unknown"


def test_every_indicator_member_is_curated_with_a_publishing_cycle() -> None:
    curated = {
        seed.series_id(key): seed
        for key, cfg in load_provider_configs().items()
        for seed in cfg.seed_series
    }
    for definition in CANONICAL_INDICATORS.values():
        ids = [m.series_id for m in definition.members]
        assert len(ids) == len(set(ids))
        for member in definition.members:
            assert member.series_id in curated, member.series_id
            assert curated[member.series_id].max_age_days > 0
            SeriesID.parse(member.series_id)


def test_curated_series_ids_are_unique() -> None:
    for cfg in load_provider_configs().values():
        ids = [s.series_id(cfg.key) for s in cfg.seed_series]
        assert len(ids) == len(set(ids)), cfg.key


# --- Upstream failures ------------------------------------------------------------------------


def test_gateway_error_is_retried_once_and_does_not_count_as_a_failure() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(504 if len(calls) == 1 else 200, content=b"ok", request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _s: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    hosts = frozenset({"example.test"})
    resp = transport.get("https://example.test/x", provider="p", allowed_hosts=hosts)
    assert (resp.status_code, len(calls)) == (200, 2)
    assert transport._breakers == {}

    calls.clear()
    with quick_fail(5.0), pytest.raises(CentralBankError):
        transport.get("https://example.test/x", provider="p", allowed_hosts=hosts)
    assert len(calls) == 1, "a caller holding a cached copy must not wait for a retry"


def test_read_timeout_is_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _s: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(CentralBankError) as err:
        transport.get(
            "https://example.test/x", provider="p", allowed_hosts=frozenset({"example.test"})
        )
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE and err.value.retryable
    assert len(calls) == 1


@pytest.mark.surface("sdk:CentralBankService.get_many")
def test_failed_batch_serves_cached_copies_without_repeating_the_failure(tmp_path: Path) -> None:
    """Regression: one slow ECB batch became 14 single requests and opened the breaker."""
    clock = [NOW]
    calls: list[str] = []
    down = [False]
    keys = ["D.USD.EUR.SP00.A", "D.GBP.EUR.SP00.A", "D.CHF.EUR.SP00.A"]

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if down[0]:
            raise httpx.ReadTimeout("slow", request=request)
        rows = b"".join(
            _csv(f"EXR.{k}", [("2026-12-21", "1.1")]).split(b"\n", 1)[1] for k in keys[:2]
        )
        return httpx.Response(
            200, content=b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n" + rows, request=request
        )

    svc = _service(tmp_path, handler, ["ecb"], clock=lambda: clock[0])
    ids = [f"ecb:EXR:{k}" for k in keys]
    first = svc.get_many(ids[:2])
    assert all(isinstance(r, SeriesData) for r in first.values()) and len(calls) == 1

    down[0] = True
    clock[0] += datetime.timedelta(hours=12)
    calls.clear()
    second = svc.get_many(ids)
    assert len(calls) == 1, calls
    for cached_id in ids[:2]:
        series = second[cached_id]
        assert isinstance(series, SeriesData) and series.stale is True
    missing = second[ids[2]]
    assert isinstance(missing, CentralBankError)
    assert missing.code == ErrorCode.PROVIDER_UNAVAILABLE
    # An explicit refresh must not quietly return old data
    refreshed = svc.get_many(ids[:2], refresh=True)
    assert all(isinstance(r, CentralBankError) for r in refreshed.values())


def test_invalid_dates_are_reported_the_same_for_one_or_many_series(tmp_path: Path) -> None:
    """Regression: with two IDs the error escaped the closed envelope as a masked traceback."""
    svc = _service(tmp_path, lambda r: httpx.Response(500, request=r), ["ecb"])
    ids = ["ecb:EXR:D.USD.EUR.SP00.A", "ecb:EXR:D.GBP.EUR.SP00.A"]

    async def run() -> None:
        async with Client(create_mcp_server(service=svc)) as client:
            for chosen in (ids[:1], ids):
                res = await client.call_tool(
                    "cb_get_series", {"series_ids": chosen, "start": "soon"}, raise_on_error=False
                )
                assert res.is_error
                assert json.loads(res.content[0].text)["error"]["code"] == "invalid_argument"

    asyncio.run(run())


def test_giving_up_early_does_not_open_the_breaker(tmp_path: Path) -> None:
    """Regression: three 12 s waits blocked a provider that answers within its normal 40 s."""
    clock = [NOW]
    slow = [False]

    def handler(request: httpx.Request) -> httpx.Response:
        if slow[0] and request.extensions["timeout"]["read"] < 15:
            raise httpx.ReadTimeout("slow", request=request)
        dataset, key = request.url.path.split("/")[-2:]
        body = _csv(f"{dataset}.{key}", [("2026-12-21", "1.1")])
        return httpx.Response(200, content=body, request=request)

    svc = _service(tmp_path, handler, ["ecb"], clock=lambda: clock[0])
    ids = [
        "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV",
        "ecb:EST:B.EU000A2X2A25.WT",
        "ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y",
        "ecb:EXR:D.USD.EUR.SP00.A",
    ]
    svc.get_many(ids)
    slow[0] = True
    clock[0] += datetime.timedelta(hours=12)
    stale = svc.get_many(ids)
    assert all(isinstance(r, SeriesData) and r.stale for r in stale.values())
    assert svc._transport.breaker_status("ecb") == (False, None)
    assert svc.get_series("ecb:EXR:D.CHF.EUR.SP00.A").latest_value == 1.1


def test_one_invalid_series_does_not_fail_the_others(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "+" in request.url.path or "ZZZ" in request.url.path:
            return httpx.Response(404, request=request)
        key = "EXR." + request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, content=_csv(key, [("2026-12-21", "1.1")]), request=request)

    svc = _service(tmp_path, handler, ["ecb"])
    out = svc.get_many(["ecb:EXR:D.USD.EUR.SP00.A", "ecb:EXR:D.ZZZ.EUR.SP00.A", "nonsense"])
    assert isinstance(out["ecb:EXR:D.USD.EUR.SP00.A"], SeriesData)
    codes = [r.code for r in out.values() if isinstance(r, CentralBankError)]
    assert codes == [ErrorCode.NOT_FOUND, ErrorCode.INVALID_ARGUMENT]


def test_search_reports_why_a_latest_value_is_missing(tmp_path: Path) -> None:
    svc = _service(tmp_path, lambda r: httpx.Response(500, request=r), ["ecb"])

    async def run() -> None:
        async with Client(create_mcp_server(service=svc)) as client:
            res = await client.call_tool(
                "cb_search_series", {"query": "3-month Euribor", "include_latest": True}
            )
            assert res.structured_content["hits"][0]["latest_error"] == "provider_unavailable"
            assert "latest value unavailable" in res.content[0].text
            none = await client.call_tool("cb_search_series", {"query": "zebra crossing"})
            assert "cb_compare_indicators" in none.structured_content["hint"]

    asyncio.run(run())


# --- SDMX dialects without a key column ---------------------------------------------------------

BIS_ROWS = (
    b"FREQ,REF_AREA,UNIT_MEASURE,UNIT_MULT,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n"
    b"M,GB,771,0,2026-10,3.6,A\nM,US,771,0,2026-10,3.7,A\n"
)
NB_ROWS = (
    b"FREQ;Frequency;BASE_CUR;Base Currency;QUOTE_CUR;Quote Currency;TENOR;Tenor;"
    b"DECIMALS;TIME_PERIOD;OBS_VALUE\n"
    b"B;Business;USD;US dollar;NOK;Norwegian krone;SP;Spot;4;2026-12-21;9.95\n"
    b"B;Business;EUR;Euro;NOK;Norwegian krone;SP;Spot;4;2026-12-21;10.65\n"
)


def test_keyless_dialects_rebuild_series_ids(tmp_path: Path) -> None:
    """Regression: select() returned an empty list for BIS, Eurostat, Norges Bank and NBB."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        body = NB_ROWS if "norges" in request.url.host else BIS_ROWS
        return httpx.Response(200, content=body, request=request)

    svc = _service(tmp_path, handler, ["bis", "nb"])
    ids = [s.series_id for s in svc.select("bis", "WS_LONG_CPI", "M..771", last_n=1)]
    assert ids == ["bis:WS_LONG_CPI:M.GB.771", "bis:WS_LONG_CPI:M.US.771"]
    ids = [s.series_id for s in svc.select("nb", "EXR", "B..NOK.SP", last_n=1)]
    assert ids == ["nb:EXR:B.USD.NOK.SP", "nb:EXR:B.EUR.NOK.SP"]

    calls.clear()
    out = svc.get_many(["bis:WS_LONG_CPI:M.GB.771", "bis:WS_LONG_CPI:M.US.771"])
    values = [r.latest_value for r in out.values() if isinstance(r, SeriesData)]
    assert values == [3.6, 3.7]
    assert len(calls) == 1 and "GB+US" in calls[0]
    gb = out["bis:WS_LONG_CPI:M.GB.771"]
    assert isinstance(gb, SeriesData)
    assert gb.unit == "Year-on-year changes, in per cent"
    assert gb.title.startswith("United Kingdom CPI")
    assert gb.source_url.endswith("BIS,WS_LONG_CPI,1.0/M.GB.771")


def test_incomplete_key_never_mixes_two_series(tmp_path: Path) -> None:
    """BIS accepts a key without its last dimension and returns the index and its change together."""
    body = (
        b"FREQ,REF_AREA,UNIT_MEASURE,UNIT_MULT,TIME_PERIOD,OBS_VALUE\n"
        b"M,GB,628,0,2026-10,151.2\nM,GB,771,0,2026-10,3.6\n"
    )
    svc = _service(tmp_path, lambda r: httpx.Response(200, content=body, request=r), ["bis"])
    for fetch in (
        lambda: svc.get_series("bis:WS_LONG_CPI:M.GB"),
        lambda: svc.select("bis", "WS_LONG_CPI", "M.GB", last_n=1),
        lambda: svc.select("bis", "WS_LONG_CPI", "M.GB+US", last_n=1),
    ):
        with pytest.raises(CentralBankError) as err:
            fetch()
        assert err.value.code == ErrorCode.INVALID_ARGUMENT
        assert "every dimension" in err.value.message


def test_oversized_series_is_fetched_without_row_notes(tmp_path: Path) -> None:
    """Regression: BIS repeats pages of notes per row, so Japan's rate passed the 16 MiB cap."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url.query, "ascii"))
        if "detail=dataonly" in seen[-1]:
            return httpx.Response(
                200,
                content=b"FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\nD,JP,2026-12-15,1.25\n",
                request=request,
            )
        if "lastNObservations=1" in seen[-1]:
            row = b"FREQ,REF_AREA,UNIT_MEASURE,UNIT_MULT,TIME_PERIOD,OBS_VALUE\n"
            row += b"D,JP,368,0,2026-12-15,1.25\n"
            return httpx.Response(200, content=row, request=request)
        return httpx.Response(200, content=b"x" * 5000, request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        max_response_bytes=1000,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(
        cache_dir=tmp_path, enabled_providers=["bis"], transport=transport, clock=lambda: NOW
    )
    series = svc.get_series("bis:WS_CBPOL:D.JP")
    assert (series.latest_value, series.unit) == (1.25, "Per cent per year")
    assert len(seen) == 3  # full, unit description, values only


DK_POLICY = "nationalbanken:DNRENTD:INSTRUMENT=OIBNAA,LAND=DK,OPGOER=E"


def _danish_handler(windows: list[str], slow: list[bool]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        full = "7500" in request.content.decode()
        windows.append("full" if full else "recent")
        if full and slow[0]:
            raise httpx.ReadTimeout("slow", request=request)
        old = "OIBNAA;DK;E;1999M01D13;3.75\n" if full else ""
        rows = f"INSTRUMENT;LAND;OPGOER;TID;INDHOLD\n{old}OIBNAA;DK;E;2026M12D21;2.35\n"
        return httpx.Response(200, content=rows.encode(), request=request)

    return handler


def test_danish_history_is_quick_now_and_complete_later(tmp_path: Path) -> None:
    """Regression: every interactive call waited 38 s for full history and then lost it."""
    clock = [NOW]
    windows: list[str] = []
    slow = [False]
    handler = _danish_handler(windows, slow)
    interactive = _service(tmp_path, handler, ["nationalbanken"], clock=lambda: clock[0])
    first = interactive.get_series(DK_POLICY)
    assert windows == ["recent"] and "500" in first.attributes["history"]

    background = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["nationalbanken"],
        clock=lambda: clock[0],
        transport=Transport(
            min_interval_seconds=0.0,
            sleeper=lambda _s: None,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            patience=2.5,
        ),
    )
    background.revalidate_series(DK_POLICY)
    assert windows == ["recent", "full"]

    # Neither a later quick refresh nor a slow background one may lose the older data
    slow[0] = True
    for refetch in (
        lambda: interactive.get_series(DK_POLICY),
        lambda: interactive.get_series(DK_POLICY, refresh=True),
        lambda: background.revalidate_series(DK_POLICY),
    ):
        clock[0] += datetime.timedelta(hours=12)
        refetch()
        series = interactive.get_series(DK_POLICY)
        assert [o.value for o in series.observations] == [3.75, 2.35]
        assert "history" not in series.attributes


def test_oversized_batch_is_repeated_as_one_batch(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "lastNObservations=1" in calls[-1]:
            head = b"FREQ,REF_AREA,UNIT_MEASURE,UNIT_MULT,TIME_PERIOD,OBS_VALUE\n"
            rows = b"D,JP,368,0,2026-12-15,1.25\nD,US,368,0,2026-12-15,4.125\n"
            return httpx.Response(200, content=head + rows, request=request)
        if "detail=dataonly" not in calls[-1]:
            return httpx.Response(200, content=b"x" * 5000, request=request)
        rows = b"FREQ,REF_AREA,TIME_PERIOD,OBS_VALUE\nD,JP,2026-12-15,1.25\nD,US,2026-12-15,4.125\n"
        return httpx.Response(200, content=rows, request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        max_response_bytes=1000,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["bis"], transport=transport)
    out = svc.get_many(["bis:WS_CBPOL:D.JP", "bis:WS_CBPOL:D.US"])
    assert [r.latest_value for r in out.values() if isinstance(r, SeriesData)] == [1.25, 4.125]
    assert len(calls) == 3 and all("JP+US" in c or "JP%2BUS" in c for c in calls)


def test_a_comparison_names_the_countries_it_has_no_data_for(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression: asked for DE, FR and GB unemployment, the UK was missing without a word."""

    def handler(request: httpx.Request) -> httpx.Response:
        body = (
            b"freq,s_adj,age,unit,sex,geo,TIME_PERIOD,OBS_VALUE\n"
            b"M,SA,TOTAL,PC_ACT,T,DE,2026-10,4.1\n"
        )
        return httpx.Response(200, content=body, request=request)

    svc = _service(tmp_path, handler, ["ecb", "estat"])
    ask = {"indicator": "unemployment_rate", "countries": ["DE", "uk", "GB", "XX"]}
    assert svc.compare_indicators("unemployment_rate", countries=ask["countries"]).not_covered == (
        "GB",
        "XX",
    )
    by_provider = svc.compare_indicators(
        "unemployment_rate", countries=["DE"], providers=["estat", "ecb", "typo"]
    )
    assert by_provider.not_covered == ("ecb", "typo")
    assert svc.compare_indicators("unemployment_rate", countries=["ALL"]).not_covered == ()

    async def over_mcp() -> Any:
        async with Client(create_mcp_server(service=svc)) as client:
            return await client.call_tool("cb_compare_indicators", ask)

    result = asyncio.run(over_mcp())
    assert result.structured_content["entries"][0]["latest_value"] == 4.1
    assert result.structured_content["not_covered"] == ["GB", "XX"]
    assert "No series for: GB, XX" in result.content[0].text
    assert main(["compare", "unemployment_rate", "--countries", "DE,GB"], service=svc) == 0
    assert "No series for: GB" in capsys.readouterr().out


def test_large_batches_are_refreshed_in_parts() -> None:
    """Regression: 281 annual IMF series at once took 250 MB, half of what the container may use."""
    ids = [f"imf:WEO:{n:03}.LUR.A" for n in range(2 * MAX_BATCH + 1)]
    refresher = BackgroundRevalidator(series_targets=[(i, "imf", "A") for i in ids])
    batches = refresher._due_batches()
    assert [len(b) for b in batches] == [MAX_BATCH, MAX_BATCH, 1]
    assert [sid for batch in batches for sid, _, _ in batch] == ids


def test_the_refresher_asks_once_per_group_and_waits_when_told_to(tmp_path: Path) -> None:
    """One request per country would exceed the OECD's hourly allowance on its own."""
    seen: list[str] = []
    limited = True

    def handler(request: httpx.Request) -> httpx.Response:
        areas, rest = request.url.path.rsplit("/", 1)[-1].split(".", 1)
        seen.append(areas)
        if limited:
            return httpx.Response(429, request=request)
        head = (
            "REF_AREA,FREQ,MEASURE,UNIT_MEASURE,ACTIVITY,ADJUSTMENT,TRANSFORMATION,"
            "TIME_PERIOD,OBS_VALUE\n"
        )
        rows = "".join(f"{a},{rest.replace('.', ',')},2026-11,4.0\n" for a in areas.split("+"))
        return httpx.Response(200, content=(head + rows).encode(), request=request)

    ids = [f"oecd:KEI:{a}.M.UNEMP.PT_LF._T.Y._Z" for a in ("USA", "JPN", "CAN")]
    refresher = BackgroundRevalidator(series_targets=[(i, "oecd", "M") for i in ids])
    svc = _service(tmp_path, handler, ["oecd"])
    (batch,) = refresher._due_batches()
    refresher._check_batch(svc, batch)
    wait = min(refresher._next_due.values()) - time.monotonic()
    assert 3500 < wait <= 3600 and set(seen) == {"USA+JPN+CAN"}
    assert refresher._due_batches() == []

    limited = False
    seen.clear()
    refresher._next_due.clear()
    refresher._check_batch(_service(tmp_path / "later", handler, ["oecd"]), batch)
    assert seen == ["USA+JPN+CAN"]
    assert min(refresher._next_due.values()) - time.monotonic() > 4 * 3600


def test_oversized_response_keeps_the_scale_of_its_values(tmp_path: Path) -> None:
    """Regression: without row notes BIS also drops UNIT_MULT, so USD 123 bn became USD 123."""

    def handler(request: httpx.Request) -> httpx.Response:
        query, key = str(request.url.query, "ascii"), request.url.path.rsplit("/", 1)[-1]
        areas = key.split(".")[1].split("+")
        if "detail=dataonly" in query:
            head = "FREQ,BORROWERS_CTY,TIME_PERIOD,OBS_VALUE\n"
            rows = [f"Q,{a},2026-Q{n},{n}23\n" for a in areas for n in (1, 2)]
        elif "lastNObservations=1" in query:
            head = "FREQ,BORROWERS_CTY,UNIT_MEASURE,UNIT_MULT,TITLE,TIME_PERIOD,OBS_VALUE\n"
            rows = [f"Q,{a},USD,9,Credit to {a},2026-Q2,223\n" for a in areas]
        else:
            return httpx.Response(200, content=b"x" * 5000, request=request)
        return httpx.Response(200, content=(head + "".join(rows)).encode(), request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        max_response_bytes=1000,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["bis"], transport=transport)
    batch = svc.get_many(["bis:WS_TC:Q.DE", "bis:WS_TC:Q.FR"])
    single = svc.get_series("bis:WS_TC:Q.IT")
    for series in (*batch.values(), single):
        assert isinstance(series, SeriesData)
        assert (series.unit_multiplier, series.unit) == (9, "USD")
        assert series.title.startswith("Credit to")
        assert [o.value for o in series.observations] == [123.0, 223.0]


@pytest.mark.parametrize(
    "described",
    [
        "Q,DE,USD,,Credit,2026-Q2,223\n",  # blank multiplier
        "Q,FR,USD,3,Credit,2026-Q2,223\n",  # another series
        "Q,DE,USD,--9,Credit,2026-Q2,223\n",  # not a number
        "",
    ],
)
def test_oversized_response_without_a_proven_scale_is_refused(
    tmp_path: Path, described: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        query = str(request.url.query, "ascii")
        if "detail=dataonly" in query:
            body = "FREQ,BORROWERS_CTY,TIME_PERIOD,OBS_VALUE\nQ,DE,2026-Q2,223\n"
        elif "lastNObservations=1" in query:
            head = "FREQ,BORROWERS_CTY,UNIT_MEASURE,UNIT_MULT,TITLE,TIME_PERIOD,OBS_VALUE\n"
            body = head + described if described else ""
        else:
            body = "x" * 5000
        return httpx.Response(200, content=body.encode(), request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        max_response_bytes=1000,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["bis"], transport=transport)
    with pytest.raises(CentralBankError) as err:
        svc.get_series("bis:WS_TC:Q.DE")
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert svc._cache.get_series("bis:WS_TC:Q.DE") is None


@pytest.mark.parametrize("multiplier", ["--9", "9.5", "bn"])
def test_an_unreadable_multiplier_never_replaces_good_data(tmp_path: Path, multiplier: str) -> None:
    """Regression: it was read as 0, turning USD 123 bn into USD 123."""
    sent = "9"

    def handler(request: httpx.Request) -> httpx.Response:
        head = "FREQ,BORROWERS_CTY,UNIT_MEASURE,UNIT_MULT,TIME_PERIOD,OBS_VALUE\n"
        body = f"{head}Q,DE,USD,{sent},2026-Q2,123\n"
        return httpx.Response(200, content=body.encode(), request=request)

    transport = Transport(
        min_interval_seconds=0.0, client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["bis"], transport=transport)
    assert svc.get_series("bis:WS_TC:Q.DE").unit_multiplier == 9
    sent = multiplier
    with pytest.raises(CentralBankError) as err:
        svc.get_series("bis:WS_TC:Q.DE", refresh=True)
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert svc.get_series("bis:WS_TC:Q.DE").unit_multiplier == 9


def test_values_of_another_series_are_never_filed_under_the_requested_one(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if "bis" in host:
            body = "FREQ,BORROWERS_CTY,UNIT_MULT,TIME_PERIOD,OBS_VALUE\nQ,FR,9,2026-Q2,456\n"
        elif "norges" in host:
            body = NB_ROWS.decode().split("\nB;Business;EUR")[0] + "\n"
        else:
            body = "DATAFLOW,freq,geo,TIME_PERIOD,OBS_VALUE\nX,M,FR,2026-10,8.3\n"
        return httpx.Response(200, content=body.encode(), request=request)

    svc = _service(tmp_path, handler, ["bis", "estat", "nb"])
    for sid in ("bis:WS_TC:Q.DE", "estat:une_rt_m:M.DE", "nb:EXR:B.EUR.NOK.SP"):
        with pytest.raises(CentralBankError):
            svc.get_series(sid)
        assert svc._cache.get_series(sid) is None
    assert svc.get_series("nb:EXR:B.USD.NOK.SP").latest_value == 9.95


def test_incomplete_key_is_refused_even_when_periods_do_not_overlap(tmp_path: Path) -> None:
    bis = (
        b"FREQ,REF_AREA,VALUE,UNIT_MEASURE,TIME_PERIOD,OBS_VALUE\n"
        b"Q,DE,R,628,2020-Q4,101\nQ,DE,N,771,2021-Q1,3.1\n"
    )
    ecb = (
        b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n"
        b"EXR.D.USD.EUR.SP00.A,D,2026-12-20,1.1\nEXR.D.USD.EUR.SP00.E,D,2026-12-21,1.2\n"
    )
    svc = _service(
        tmp_path,
        lambda r: httpx.Response(200, content=bis if "bis" in r.url.host else ecb, request=r),
        ["bis", "ecb"],
    )
    for sid in ("bis:WS_SPP:Q.DE", "ecb:EXR:D.USD.EUR.SP00"):
        with pytest.raises(CentralBankError) as err:
            svc.get_series(sid)
        assert err.value.code == ErrorCode.INVALID_ARGUMENT
    both = svc.select("ecb", "EXR", "all", last_n=1)
    assert len(both) == 2
    with pytest.raises(CentralBankError):
        svc.select("bis", "WS_SPP", "all", last_n=1)


def test_empty_or_racing_danish_refresh_never_erases_history(tmp_path: Path) -> None:
    clock = [NOW]
    windows: list[str] = []
    empty = [False]
    normal = _danish_handler(windows, [False])

    def handler(request: httpx.Request) -> httpx.Response:
        if empty[0]:
            return httpx.Response(
                200, content=b"INSTRUMENT;LAND;OPGOER;TID;INDHOLD\n", request=request
            )
        response: httpx.Response = normal(request)
        return response

    svc = _service(tmp_path, handler, ["nationalbanken"], clock=lambda: clock[0])
    svc.get_series(DK_POLICY)
    recent = svc._cache.get_series(DK_POLICY)
    assert recent is not None

    # The background refresher stores full history after an interactive call has read the cache
    older = Observation("1999-01-13", DAY(1999, 1, 13), 3.75)
    full = replace(recent[0], observations=(older, *recent[0].observations), attributes={})
    svc._cache.put_series(full)
    svc._cache.put_series(recent[0], keep_older=True)
    kept = svc.get_series(DK_POLICY)
    assert [o.value for o in kept.observations] == [3.75, 2.35]
    assert "history" not in kept.attributes

    empty[0] = True
    clock[0] += datetime.timedelta(hours=12)
    after = svc.get_series(DK_POLICY)
    assert after.stale and [o.value for o in after.observations] == [3.75, 2.35]


def test_native_frequencies_are_recognised_without_a_curated_entry() -> None:
    assert [_frequency_from_code(c) for c in ("IUDBEDR", "LPMAUYN", "LPQB3PS", "X")] == [
        "D",
        "M",
        "Q",
        "D",
    ]
    assert normalize_period("30 Sep 2026", "Q") == ("2026-Q3", DAY(2026, 9, 30))
    assert normalize_period("2026-05-31", "Q") == ("2026-Q2", DAY(2026, 6, 30))
    assert normalize_period("31 Dec 2025", "A") == ("2025", DAY(2025, 12, 31))


# --- Local databases -----------------------------------------------------------------------------


def _one_point() -> SeriesData:
    return SeriesData(
        series_id="ecb:X:Y",
        provider="ecb",
        dataset="X",
        key="Y",
        title="t",
        frequency="D",
        unit=None,
        unit_multiplier=0,
        source_url="",
        last_updated=None,
        fetched_at=NOW.isoformat(),
        observations=(Observation("2026-12-21", DAY(2026, 12, 21), 1.0),),
    )


def test_locked_cache_is_never_deleted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: a lock during an upgrade was mistaken for corruption and wiped the cache."""
    store = CacheStore(tmp_path)
    store.put_series(_one_point())
    holder = sqlite3.connect(store.db_path, isolation_level=None)
    holder.execute("DROP INDEX idx_observations_date_period")  # leaves an upgrade to apply
    holder.execute("BEGIN IMMEDIATE")
    real_connect = CacheStore._connect

    def impatient(self: CacheStore) -> sqlite3.Connection:
        conn = real_connect(self)
        conn.execute("PRAGMA busy_timeout=20")
        return conn

    monkeypatch.setattr(CacheStore, "_connect", impatient)
    with pytest.raises(CentralBankError) as err:
        CacheStore(tmp_path)
    assert err.value.retryable and "locked" in err.value.message
    holder.execute("ROLLBACK")
    holder.close()
    assert CacheStore(tmp_path).get_series("ecb:X:Y") is not None


def test_locked_supervisory_store_is_never_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from centralbank_data.supervisory import store as store_module

    path = SupervisoryStore(tmp_path).db_path
    holder = sqlite3.connect(path, isolation_level=None)
    holder.execute("PRAGMA user_version = 1")  # leaves an upgrade to apply
    holder.execute("CREATE TABLE keepsake (x)")
    holder.execute("BEGIN IMMEDIATE")
    real_connect = store_module._connect_sqlite

    def impatient(db_path: Path) -> sqlite3.Connection:
        conn = real_connect(db_path)
        conn.execute("PRAGMA busy_timeout=20")
        return conn

    monkeypatch.setattr(store_module, "_connect_sqlite", impatient)
    with pytest.raises(CentralBankError):
        SupervisoryStore(tmp_path)
    holder.execute("ROLLBACK")
    assert holder.execute("SELECT COUNT(*) FROM keepsake").fetchone() == (0,)
    holder.close()


def test_cache_damaged_beyond_its_header_is_fully_usable_after_repair(tmp_path: Path) -> None:
    """Regression: this repair path forgot one table, so describing datasets then crashed."""
    store = CacheStore(tmp_path)
    store.put_series(_one_point())
    conn = sqlite3.connect(store.db_path, isolation_level=None)
    conn.execute("DROP INDEX idx_observations_date_period")
    page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name='observations'").fetchone()
    size = conn.execute("PRAGMA page_size").fetchone()[0]
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    with store.db_path.open("r+b") as fp:
        fp.seek((page[0] - 1) * size)
        fp.write(b"\xff" * size)
    repaired = CacheStore(tmp_path)
    assert repaired.get_dataset_schema("ecb", "EXR") is None
    repaired.put_series(_one_point())


@pytest.mark.parametrize("name", ["store.sqlite", "supervisory.sqlite"])
def test_damaged_database_is_rebuilt_and_usable_at_once(tmp_path: Path, name: str) -> None:
    (tmp_path / name).write_bytes(b"this is not a database" * 100)
    if name == "store.sqlite":
        store = CacheStore(tmp_path)
        store.put_series(_one_point())
        assert store.get_series("ecb:X:Y") is not None
    else:
        assert SupervisoryStore(tmp_path).synced_digests("TE2025") == {}


def test_late_recovery_never_deletes_a_database_another_process_repaired(tmp_path: Path) -> None:
    """Two processes see the damaged file; the slower one must notice it was already rebuilt."""
    path = tmp_path / "store.sqlite"
    path.write_bytes(b"this is not a database" * 100)
    probe = sqlite3.connect(path)
    with pytest.raises(sqlite3.DatabaseError) as seen:
        probe.execute("PRAGMA user_version").fetchone()
    probe.close()
    CacheStore(tmp_path).put_series(_one_point())  # the faster process repairs and fills it
    discard_if_damaged(path, seen.value)
    assert CacheStore(tmp_path).get_series("ecb:X:Y") is not None


def test_processes_starting_together_share_one_new_database(tmp_path: Path) -> None:
    """Regression: the second process hit 'table already exists' and would delete the file."""
    script = (
        "import sys, pathlib\n"
        "from centralbank_data.cache import CacheStore\n"
        "from centralbank_data.supervisory.store import SupervisoryStore\n"
        "sys.stdin.readline()\n"
        "for n in range(6):\n"
        "    d = pathlib.Path(sys.argv[1]) / str(n)\n"
        "    CacheStore(d); SupervisoryStore(d)\n"
    )
    workers = [
        subprocess.Popen(
            [sys.executable, "-c", script, str(tmp_path)],
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(6)
    ]
    for worker in workers:
        assert worker.stdin is not None
        worker.stdin.write("go\n")
        worker.stdin.flush()
    for worker in workers:
        _, stderr = worker.communicate(timeout=60)
        assert worker.returncode == 0, stderr


# --- Background refresher ------------------------------------------------------------------------


def test_refresher_keeps_every_indicator_member_warm() -> None:
    targets = {sid for sid, _, _ in default_canonical_series()}
    members = {m.series_id for d in CANONICAL_INDICATORS.values() for m in d.members}
    assert targets == members
    refresher = BackgroundRevalidator(series_targets=[])
    assert refresher.interval_for("ecb", "D") == 20 * 60
    assert refresher.interval_for("ecb", "M") == 5 * 3600
    assert refresher.interval_for("estat", "Q") == 5 * 3600


def test_expired_catalogs_are_refreshed_and_failures_keep_the_old_one(tmp_path: Path) -> None:
    """Regression: catalogs only refreshed when a dataset lookup missed, so they aged for weeks."""
    clock = [NOW]
    svc = _service(
        tmp_path, lambda r: httpx.Response(500, request=r), ["boe", "ecb"], clock=lambda: clock[0]
    )
    svc._cache.put_catalog("ecb", [DatasetInfo("ecb", "EXR", "ECB", "Exchange Rates")])
    svc.sync_catalog("boe")
    assert svc.refresh_expired_catalogs() == {}
    clock[0] += datetime.timedelta(days=8)
    assert {p.provider: p.catalog_expired for p in svc.list_providers()} == {
        "boe": True,
        "ecb": True,
    }
    assert svc.refresh_expired_catalogs() == {
        "boe": "1 datasets",
        "ecb": "provider_unavailable",
    }
    assert svc._cache.get_dataset("ecb", "EXR") is not None


# --- Supervisory names and units ---------------------------------------------------------------------------


def test_bank_names_match_whatever_legal_form_is_typed(tmp_path: Path) -> None:
    store = SupervisoryStore(tmp_path)
    conn = sqlite3.connect(store.db_path)
    for lei, name in (
        ("7LTWFZYICNSX8D621K86", "DEUTSCHE BANK AKTIENGESELLSCHAFT"),
        ("529900HNOAA1KXQJUQ27", "DZ BANK AG Deutsche Zentral-Genossenschaftsbank"),
        ("2W8N8UU78PMDQKZENC08", "Intesa Sanpaolo S.p.A."),
    ):
        upsert_institution(conn, lei=lei, exercise="TE2025", name=name, country="DE")
    rebuild_institutions_fts(conn)
    conn.commit()
    conn.row_factory = sqlite3.Row
    for typed in ("Deutsche Bank AG", "Deutsche Bank", "deutsche bank aktiengesellschaft"):
        ids, _ = store._resolve_bank_ids(conn, [typed])
        assert len(ids) == 1, typed
        assert store.search_banks(typed)[0].canonical_lei == "7LTWFZYICNSX8D621K86", typed
    assert len(store._resolve_bank_ids(conn, ["Intesa Sanpaolo SpA"])[0]) == 1
    conn.close()


def test_every_official_item_has_a_unit_consistent_with_its_values() -> None:
    """Regression: CET1 capital of 48,444 (EUR mn) was labelled a ratio, and ratios EUR mn.

    The fixture lists every item in EBA's dictionaries with the largest magnitude observed.
    """
    units = load_supervisory_units()
    fixture = Path(__file__).parent / "fixtures" / "eba_items.csv"
    with fixture.open(encoding="utf-8", newline="") as fp:
        items = list(csv.DictReader(fp))
    assert len(items) > 450
    for item in items:
        code = "25" + item["suffix"]
        unit = units.resolve(code, template=item["template"])
        largest = float(item["max_abs_observed"]) if item["max_abs_observed"] else None
        label = item["label"].lower()
        where = (code, item["label"], unit, largest)
        assert unit in {"eur_mn", "ratio", "code"}, where
        if unit == "ratio" and largest is not None:
            assert largest <= 10, where
        if largest is not None and largest > 10:
            assert unit == "eur_mn", where
        if "capital ratio" in label or "percentage of" in label or label.startswith("leverage rat"):
            assert unit == "ratio" or "exposure measure" in label, where


def test_version_has_one_source() -> None:
    assert f"centralbank-data/{__version__} " in DEFAULT_USER_AGENT
    assert __version__ != "0+unknown"


def test_stream_to_file_retries_503_and_honors_provider_timeout(tmp_path: Path) -> None:
    """stream_to_file shares retry + provider timeout logic with get()/post()."""
    seen_timeouts: list[float] = []
    attempts = 0
    payload = b"col1,col2\n1,2\n"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        seen_timeouts.append(float(request.extensions["timeout"]["read"]))
        if attempts == 1:
            return httpx.Response(503, request=request)
        return httpx.Response(200, content=payload, request=request)

    transport = Transport(
        min_interval_seconds=0.0,
        sleeper=lambda _: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    transport.set_provider_timeout("eba", 17.5)
    dest = tmp_path / "out.csv"
    resp = transport.stream_to_file(
        "https://example.test/file.csv",
        dest,
        provider="eba",
        allowed_hosts=frozenset({"example.test"}),
    )

    assert attempts == 2
    assert seen_timeouts == [17.5, 17.5]
    assert dest.read_bytes() == payload
    assert resp.bytes_written == len(payload)
    assert transport.breaker_status("eba") == (False, None)


@pytest.mark.parametrize(("working", "expected"), [(0, "failed"), (1, "partial"), (2, "complete")])
def test_comparison_fetch_status(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], working: int, expected: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if working and request.url.host == "data-api.ecb.europa.eu":
            return httpx.Response(
                200, content=_csv("FM.D.U2.EUR.4F.KR.DFR.LEV", [("2026-12-21", "2")])
            )
        if working == 2:
            return httpx.Response(
                200, text="INSTRUMENT;LAND;OPGOER;TID;INDHOLD\nOIBNAA;DK;E;2026M12D21;2.35\n"
            )
        return httpx.Response(429, headers={"Retry-After": "45"})

    svc = _service(tmp_path, handler, ["ecb", "nationalbanken"])
    ask = {"indicator": "policy_rate", "countries": ["EA", "DK", "XX"], "as_of": "1990-01-01"}
    comparison = svc.compare_indicators(
        "policy_rate", countries=["EA", "DK", "XX"], as_of="1990-01-01"
    )
    assert comparison.status == expected
    assert comparison.not_covered == ("XX",)
    assert all(e.as_of_value is None for e in comparison.entries)
    rc = main(
        ["compare", "policy_rate", "--countries", "EA,DK,XX", "--format", "json"], service=svc
    )
    output = capsys.readouterr()
    assert rc == (1 if working == 0 else 0)
    data = json.loads(output.out)
    assert data["status"] == expected
    assert [row["ok"] for row in data["entries"]] == [working >= 1, working == 2]
    if working < 2:
        assert data["entries"][-1]["error"]["code"] == "rate_limited"
    if working == 0:
        assert "failed" in output.err

    async def over_mcp() -> Any:
        async with Client(create_mcp_server(service=svc)) as client:
            return await client.call_tool("cb_compare_indicators", ask, raise_on_error=False)

    result = asyncio.run(over_mcp())
    assert result.is_error == (working == 0)
    if not working:
        assert result.structured_content is None
        error = json.loads(result.content[0].text)["error"]
        assert error["code"] == "rate_limited" and error["retry_after_seconds"] > 0
    else:
        assert result.structured_content["status"] == expected
        assert len(result.structured_content["entries"]) == 2
        if working == 1:
            assert "partial" in result.content[0].text


def test_maintenance_redirect_keeps_cached_data(tmp_path: Path) -> None:
    clock = [NOW]
    hosts = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if len(hosts) == 1:
            return httpx.Response(
                200,
                text="DATAFLOW,FREQ,EXR_CURRENCY,TIME_PERIOD,OBS_VALUE\nBE2:DF_EXR(1.0),D,USD,2026-12-21,1.05\n",
            )
        return httpx.Response(302, headers={"Location": "https://www.nbb.be/en/maintenance"})

    svc = _service(tmp_path, handler, ["nbb"], clock=lambda: clock[0])
    sid = "nbb:DF_EXR:D.USD.EUR.SP00.A"
    assert svc.get_series(sid).latest_value == 1.05
    clock[0] += datetime.timedelta(days=1)
    assert svc.get_series(sid).stale
    with pytest.raises(CentralBankError) as err:
        svc.get_series(sid, refresh=True)
    assert err.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert hosts == ["nsidisseminate-stat.nbb.be"] * 3
