"""Tests for v0.5.0 concurrency, non-destructive DSD caching, BdE coalescing, and compare_to."""

from __future__ import annotations

import asyncio
import datetime
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastmcp import Client

from centralbank_data.cache import CacheStore
from centralbank_data.mcp.server import create_mcp_server
from centralbank_data.models import DatasetInfo, DimensionInfo
from centralbank_data.service import CentralBankService
from centralbank_data.transport import HttpResponse, Transport
from tests.conftest import make_ecb_fake_transport


def test_transport_pacing_is_thread_safe() -> None:
    """Concurrent calls to Transport._pace() on the same host reserve distinct spaced slots."""
    sleeps: list[float] = []
    lock = threading.Lock()
    now = 100.0

    def fake_clock() -> float:
        return now

    def fake_sleep(dt: float) -> None:
        with lock:
            sleeps.append(round(dt, 4))

    tr = Transport(min_interval_seconds=0.25, clock=fake_clock, sleeper=fake_sleep)
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(tr._pace, "data-api.ecb.europa.eu") for _ in range(4)]
            for f in futs:
                f.result()
        # 1st thread gets 0s wait; threads 2..4 reserve 0.25s, 0.50s, 0.75s
        assert sorted(sleeps) == [0.25, 0.5, 0.75]
    finally:
        tr.close()


def test_cache_non_destructive_schema_upgrade_preserves_catalog(tmp_path: Path) -> None:
    """Opening an existing v1 SQLite cache adds dataset_schemas without dropping synced catalogs."""
    store1 = CacheStore(cache_dir=tmp_path)
    store1.put_catalog(
        "ecb",
        [DatasetInfo(provider="ecb", dataset_id="EXR", agency_id="ECB", name="Exchange Rates")],
    )
    # Simulate an older v0.4.1 database that did not have dataset_schemas yet
    conn = sqlite3.connect(store1.db_path)
    conn.execute("DROP TABLE dataset_schemas")
    conn.commit()
    conn.close()

    # Re-opening must create dataset_schemas additively AND keep catalog_datasets intact
    store2 = CacheStore(cache_dir=tmp_path)
    assert store2.get_dataset("ecb", "EXR") is not None
    dims = [
        DimensionInfo(
            dimension_id="CURRENCY",
            position=1,
            name="Currency",
            codelist_id="CL_CURRENCY",
            codes=(("USD", "US dollar"), ("GBP", "UK pound")),
            total_codes=2,
        )
    ]
    store2.put_dataset_schema("ecb", "EXR", dims)
    loaded = store2.get_dataset_schema("ecb", "EXR")
    assert loaded == dims


def test_describe_dataset_uses_sqlite_schema_cache(tmp_path: Path) -> None:
    """Repeat describe_dataset calls (filtering & pagination) hit SQLite with 0 extra HTTP calls."""
    fake = make_ecb_fake_transport()
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["ecb"], transport=fake)
    try:
        svc.sync_catalog("ecb")
        calls_before = len(fake.calls)
        _, d1, rem1 = svc.describe_dataset("ecb:EXR", limit=2, offset=0)
        assert len(fake.calls) == calls_before + 1
        assert rem1 >= 1

        # Second call with filter and pagination must NOT hit upstream
        _, d2, rem2 = svc.describe_dataset("ecb:EXR", code_filter="GBP", limit=5, offset=0)
        assert len(fake.calls) == calls_before + 1
        assert d2[1].codes == (("GBP", "UK pound sterling"),)
        assert rem2 == 0
        assert len(d1) == 2
    finally:
        svc.close()


def test_bde_concurrent_batch_coalesces_table_download(tmp_path: Path) -> None:
    """4 parallel BdE fetches from ti_1_3 download ti_1_3.csv exactly ONCE."""
    bde_csv = (
        '"CÓDIGO DE LA SERIE",D_G0B1F0ZN,D_G0B1F0ZO,D_G0B1F0ZP,D_G0B1F0ZQ\n'
        '"NÚMERO SECUENCIAL",1,2,3,4\n'
        '"ALIAS DE LA SERIE","TI_1_3.8","TI_1_3.10","TI_1_3.11","TI_1_3.12"\n'
        '"DESCRIPCIÓN DE LA SERIE","3Y","5Y","10Y","15Y"\n'
        '"DESCRIPCIÓN DE LAS UNIDADES","%","%","%","%"\n'
        '"FRECUENCIA","DIARIA","DIARIA","DIARIA","DIARIA"\n'
        '"26 NOV 2026",3.284,3.403,3.854,4.155\n'
        '"FUENTE","BME","","","",""\n'
    ).encode("iso-8859-15")

    downloads = 0
    dl_lock = threading.Lock()

    class _SlowBdeTransport:
        def close(self) -> None:
            return None

        def breaker_status(self, provider: str) -> tuple[bool, int | None]:
            return False, None

        def get(
            self,
            url: str,
            *,
            provider: str,
            allowed_hosts: frozenset[str],
            headers: dict[str, str] | None = None,
            params: dict[str, str] | None = None,
            max_bytes: int | None = None,
            allow_redirects: bool = True,
        ) -> HttpResponse:
            nonlocal downloads
            time.sleep(0.05)
            with dl_lock:
                downloads += 1
            return HttpResponse(200, url, {}, bde_csv)

    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["bde"],
        transport=_SlowBdeTransport(),  # type: ignore[arg-type]
    )
    mcp = create_mcp_server(service=svc)

    async def run() -> None:
        async with Client(mcp) as client:
            res = await client.call_tool(
                "cb_get_series",
                {
                    "series_ids": [
                        "bde:ti_1_3:D_G0B1F0ZN",
                        "bde:ti_1_3:D_G0B1F0ZO",
                        "bde:ti_1_3:D_G0B1F0ZP",
                        "bde:ti_1_3:D_G0B1F0ZQ",
                    ],
                    "last_n": 1,
                },
            )
            assert res.structured_content is not None
            vals = [s["observations"][-1]["value"] for s in res.structured_content["series"]]
            assert vals == [3.284, 3.403, 3.854, 4.155]

    asyncio.run(run())
    assert downloads == 1


def test_comparison_closes_one_cache_snapshot_before_fetching_cold_members(tmp_path: Path) -> None:
    from dataclasses import replace
    from unittest.mock import patch

    import pytest

    from centralbank_data.cache import PARTIAL_HISTORY
    from centralbank_data.indicators import CANONICAL_INDICATORS
    from centralbank_data.models import Observation, SeriesData
    from centralbank_data.telemetry import reset_call_metrics, start_call_metrics

    now = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    members = [m for m in CANONICAL_INDICATORS["gdp_yoy"].members if m.provider == "estat"][:4]
    countries = [m.country for m in members]
    ids = [m.series_id for m in members]
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["estat"],
        transport=make_ecb_fake_transport(),
        clock=lambda: now,
    )
    series = {
        sid: SeriesData(
            series_id=sid,
            provider="estat",
            dataset=sid.split(":")[1],
            key=sid.split(":")[2],
            title="Output",
            frequency="Q",
            unit="%",
            unit_multiplier=0,
            source_url="https://example.test",
            last_updated=None,
            fetched_at=now.isoformat(),
            observations=(Observation("2026-Q3", now.date(), float(i)),),
        )
        for i, sid in enumerate(ids)
    }
    svc._cache.put_series(replace(series[ids[0]], attributes={PARTIAL_HISTORY: "recent"}))
    svc._cache.put_series(series[ids[1]])
    svc._cache.put_series(replace(series[ids[2]], fetched_at="2026-08-01T00:00:00+00:00"))

    connections: list[sqlite3.Connection] = []
    statements: list[str] = []
    connect = svc._cache._connect

    def trace() -> sqlite3.Connection:
        conn = connect()
        connections.append(conn)
        conn.set_trace_callback(statements.append)
        return conn

    def fetch(cold: list[str], *, refresh: bool) -> dict[str, SeriesData]:
        assert cold == (ids if refresh else ids[2:])
        assert len(connections) == (0 if refresh else 1)
        for conn in connections:
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                conn.execute("SELECT 1")
        return {sid: replace(series[sid], stale=not refresh and sid == ids[2]) for sid in cold}

    with patch.object(svc._cache, "_connect", trace), patch.object(svc, "get_many", fetch):
        metrics, token = start_call_metrics()
        try:
            result = svc.compare_indicators("gdp_yoy", countries=countries)
            assert metrics.cache_hits == 2
        finally:
            reset_call_metrics(token)
        assert statements.count("BEGIN") == statements.count("COMMIT") == 1
        assert [e.series_id for e in result.entries] == ids
        assert [e.as_of_value for e in result.entries] == [0.0, 1.0, 2.0, 3.0]
        assert result.entries[0].history == "recent"
        assert result.entries[2].stale
        connections.clear()
        refreshed = svc.compare_indicators("gdp_yoy", countries=countries, refresh=True)
        assert all(not e.stale and e.history is None for e in refreshed.entries)


def test_compare_indicators_compare_to_delta_over_mcp(tmp_path: Path) -> None:
    """cb_compare_indicators(compare_to=...) returns prior values and exact change in one call."""
    fake = make_ecb_fake_transport()
    fake._routes["/data/FM/D.U2.EUR.4F.KR.DFR.LEV"] = HttpResponse(
        200,
        "https://data-api.ecb.europa.eu/service/data/FM/D.U2.EUR.4F.KR.DFR.LEV",
        {},
        (
            b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n"
            b"FM.D.U2.EUR.4F.KR.DFR.LEV,D,2025-06-11,2.0\n"
            b"FM.D.U2.EUR.4F.KR.DFR.LEV,D,2026-09-16,2.5\n"
        ),
    )
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb"],
        transport=fake,
        clock=lambda: datetime.datetime(2026, 11, 30, tzinfo=datetime.UTC),
    )
    mcp = create_mcp_server(service=svc)

    async def run() -> None:
        async with Client(mcp) as client:
            res = await client.call_tool(
                "cb_compare_indicators",
                {
                    "indicator": "policy_rate",
                    "as_of": "2026-11-30",
                    "compare_to": "2025-06-30",
                },
            )
            sc = res.structured_content
            assert sc is not None
            assert sc["compare_to"] == "2025-06-30"
            e0 = sc["entries"][0]
            assert e0["as_of_value"] == 2.5
            assert e0["compare_to_value"] == 2.0
            assert e0["change"] == 0.5
            assert e0["fetched_at"] == "2026-11-30T00:00:00+00:00"

    asyncio.run(run())


def test_mcp_meta_telemetry_threadpool_and_pacing_budgets(tmp_path: Path) -> None:
    """Real Transport + Client(mcp) aggregates upstream_calls, pace_wait_ms, and payload caps."""
    import httpx

    now = [100.0]

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(dt: float) -> None:
        return None

    def handler(request: httpx.Request) -> httpx.Response:
        key = ".".join(request.url.path.split("/")[-2:])
        period = "2026-10" if ".M." in key else "2026-10-01"
        body = f"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n{key},{key.split('.')[1]},{period},2.5\n"
        return httpx.Response(200, content=body.encode(), request=request)

    tr = Transport(
        min_interval_seconds=0.25,
        clock=fake_clock,
        sleeper=fake_sleep,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["ecb"], transport=tr)
    mcp = create_mcp_server(service=svc)

    sids = [
        "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV",
        "ecb:EXR:D.USD.EUR.SP00.A",
        "ecb:HICP:M.U2.N.000000.4D0.ANR",
    ]

    async def run() -> None:
        async with Client(mcp) as client:
            # Cold 3-series fan-out on ECB (0.05s per-host override): 0+50+100 = 150ms pace wait
            r_cold = await client.call_tool("cb_get_series", {"series_ids": sids, "last_n": 1})
            assert r_cold.meta is not None
            cb_cold = r_cold.meta["cbdata"]
            assert cb_cold["cache_misses"] == 3
            assert cb_cold["cache_hits"] == 0
            assert cb_cold["upstream_calls"] == 3
            assert cb_cold["pace_wait_ms"] == 150.0
            assert cb_cold["payload_bytes"] < 4096

            # Warm repeat: 0 upstream calls, 3 cache hits, 0 pace wait
            r_warm = await client.call_tool("cb_get_series", {"series_ids": sids, "last_n": 1})
            assert r_warm.meta is not None
            cb_warm = r_warm.meta["cbdata"]
            assert cb_warm["cache_hits"] == 3
            assert cb_warm["cache_misses"] == 0
            assert cb_warm["upstream_calls"] == 0
            assert cb_warm["pace_wait_ms"] == 0.0
            assert cb_warm["payload_bytes"] < 4096

    try:
        asyncio.run(run())
    finally:
        svc.close()


def test_stale_fallback_exposes_fetched_at_and_text_marker(tmp_path: Path) -> None:
    """When upstream fails after TTL expiry, both text and structured output show stale + fetched_at."""
    from centralbank_data.errors import CentralBankError, ErrorCode

    clock_dt = [datetime.datetime(2026, 11, 1, 12, 0, tzinfo=datetime.UTC)]
    fake = make_ecb_fake_transport()
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb"],
        transport=fake,
        clock=lambda: clock_dt[0],
    )
    mcp = create_mcp_server(service=svc)
    sid = "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"

    async def run() -> None:
        async with Client(mcp) as client:
            # Prime cache on 2026-11-01
            r1 = await client.call_tool("cb_get_series", {"series_ids": [sid], "last_n": 1})
            assert r1.structured_content is not None
            assert r1.structured_content["series"][0]["fetched_at"] == "2026-11-01T12:00:00+00:00"
            assert "[STALE" not in getattr(r1.content[0], "text", "")

            # Advance past 6h daily TTL and simulate upstream outage
            clock_dt[0] = datetime.datetime(2026, 11, 2, 12, 0, tzinfo=datetime.UTC)
            orig_get = fake.get

            def failing_get(*args: object, **kwargs: object) -> HttpResponse:
                raise CentralBankError(ErrorCode.PROVIDER_UNAVAILABLE, "simulated outage")

            fake.get = failing_get  # type: ignore[method-assign]
            try:
                r2 = await client.call_tool("cb_get_series", {"series_ids": [sid], "last_n": 1})
                assert r2.structured_content is not None
                assert r2.structured_content["series"][0]["stale"] is True
                assert (
                    r2.structured_content["series"][0]["fetched_at"] == "2026-11-01T12:00:00+00:00"
                )
                assert "[STALE, fetched 2026-11-01T12:00:00+00:00]" in getattr(
                    r2.content[0], "text", ""
                )
                assert r2.meta is not None
                assert r2.meta["cbdata"]["stale_served"] == 1

                r3 = await client.call_tool("cb_compare_indicators", {"indicator": "policy_rate"})
                assert r3.structured_content is not None
                assert r3.structured_content["entries"][0]["stale"] is True
                assert "[STALE, fetched 2026-11-01T12:00:00+00:00]" in getattr(
                    r3.content[0], "text", ""
                )
            finally:
                fake.get = orig_get  # type: ignore[method-assign]

    asyncio.run(run())


def test_cache_get_series_reads_inside_transaction(tmp_path: Path) -> None:
    """CacheStore.get_series wraps series_meta + observations in a BEGIN..COMMIT read tx."""
    from centralbank_data.models import Observation, SeriesData

    store = CacheStore(cache_dir=tmp_path)
    store.put_series(
        SeriesData(
            series_id="ecb:FM:D.U2.EUR.4F.KR.DFR.LEV",
            provider="ecb",
            dataset="FM",
            key="D.U2.EUR.4F.KR.DFR.LEV",
            title="DFR",
            frequency="D",
            unit="%",
            unit_multiplier=0,
            source_url="https://example.test",
            last_updated=None,
            fetched_at=datetime.datetime.now(datetime.UTC).isoformat(),
            observations=(Observation("2026-11-01", datetime.date(2026, 11, 1), 2.5),),
        )
    )
    traced: list[str] = []
    orig_connect = store._connect

    def tracing_connect() -> sqlite3.Connection:
        conn = orig_connect()
        conn.set_trace_callback(traced.append)
        return conn

    store._connect = tracing_connect  # type: ignore[method-assign]
    res = store.get_series("ecb:FM:D.U2.EUR.4F.KR.DFR.LEV")
    assert res is not None
    upper = [s.strip().upper() for s in traced]
    begin_idx = next(i for i, s in enumerate(upper) if s == "BEGIN")
    commit_idx = next(i for i, s in enumerate(upper) if s == "COMMIT")
    selects = [i for i, s in enumerate(upper) if s.startswith("SELECT")]
    assert len(selects) == 3  # metadata, requested window, newest value
    assert all(begin_idx < i < commit_idx for i in selects)


def test_sql_slicing_and_point_lookup_use_index_without_temp_btree(tmp_path: Path) -> None:
    """SQL-side last_n and as_of point lookups use idx_observations_date_period with no temp B-tree."""
    from centralbank_data.models import Observation, SeriesData

    store = CacheStore(cache_dir=tmp_path)
    sid = "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"
    obs = tuple(
        Observation(f"2026-01-{day:02d}", datetime.date(2026, 1, day), float(day))
        for day in range(1, 21)
    )
    store.put_series(
        SeriesData(
            series_id=sid,
            provider="ecb",
            dataset="FM",
            key="D.U2.EUR.4F.KR.DFR.LEV",
            title="DFR",
            frequency="D",
            unit="%",
            unit_multiplier=0,
            source_url="https://example.test",
            last_updated=None,
            fetched_at=datetime.datetime.now(datetime.UTC).isoformat(),
            observations=obs,
        )
    )

    conn = sqlite3.connect(store.db_path)
    try:
        plan_last_n = [
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT period, obs_date, value, status FROM observations "
                "WHERE series_id = ? ORDER BY obs_date DESC, period DESC LIMIT 3",
                (sid,),
            ).fetchall()
        ]
        plan_point = [
            str(r[3])
            for r in conn.execute(
                "EXPLAIN QUERY PLAN SELECT period, obs_date, value, status FROM observations "
                "WHERE series_id = ? AND obs_date <= ? AND value IS NOT NULL "
                "ORDER BY obs_date DESC, period DESC LIMIT 1",
                (sid, "2026-01-15"),
            ).fetchall()
        ]
    finally:
        conn.close()

    assert all("TEMP B-TREE" not in step.upper() for step in plan_last_n)
    assert all("TEMP B-TREE" not in step.upper() for step in plan_point)

    got = store.get_series(sid, last_n=3)
    assert got is not None
    assert [o.value for o in got[0].observations] == [18.0, 19.0, 20.0]

    pts = store.get_series_points(
        sid,
        as_of=datetime.date(2026, 1, 15),
        compare_to=datetime.date(2026, 1, 5),
    )
    assert pts is not None
    _, latest, as_of_o, cmp_o, is_exp, partial = pts
    assert partial is None
    assert not is_exp
    assert latest is not None and latest.value == 20.0
    assert as_of_o is not None and as_of_o.value == 15.0
    assert cmp_o is not None and cmp_o.value == 5.0


def test_etag_revalidation_304_and_non_destructive_column_upgrade(tmp_path: Path) -> None:
    """ETag is persisted across non-destructive upgrades and triggers HTTP 304 on expiry."""
    import httpx

    # Simulate an older v0.5.1 database without etag_header column
    s0 = CacheStore(cache_dir=tmp_path)
    conn = sqlite3.connect(s0.db_path)
    conn.execute("ALTER TABLE series_meta DROP COLUMN etag_header")
    conn.commit()
    conn.close()

    clock_dt = [datetime.datetime(2026, 11, 1, 12, 0, tzinfo=datetime.UTC)]
    seen_inm: list[str | None] = []
    csv_body = b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nFM.D.U2.EUR.4F.KR.DFR.LEV,D,2026-10-01,2.5\n"

    def handler(request: httpx.Request) -> httpx.Response:
        inm = request.headers.get("if-none-match")
        seen_inm.append(inm)
        if inm == '"v1-etag"':
            return httpx.Response(304, headers={"ETag": '"v1-etag"'}, request=request)
        return httpx.Response(
            200,
            content=csv_body,
            headers={"ETag": '"v1-etag"'},
            request=request,
        )

    tr = Transport(
        min_interval_seconds=0.0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb"],
        transport=tr,
        clock=lambda: clock_dt[0],
    )
    try:
        sid = "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"
        r1 = svc.get_series(sid, last_n=1)
        assert r1.observations[-1].value == 2.5
        assert seen_inm == [None]

        # Advance past 6h daily TTL -> must send If-None-Match and get 304
        clock_dt[0] = datetime.datetime(2026, 11, 2, 12, 0, tzinfo=datetime.UTC)
        r2 = svc.get_series(sid, last_n=1)
        assert r2.observations[-1].value == 2.5
        assert r2.fetched_at == "2026-11-02T12:00:00+00:00"
        assert seen_inm == [None, '"v1-etag"']
    finally:
        svc.close()


def test_sdmx_single_dim_union_batching_and_fallback(tmp_path: Path) -> None:
    """Same-dataset SDMX keys differing in 1 dim batch into 1 '+' union call; 2-dim diffs don't."""
    import httpx

    from centralbank_data.service import _group_single_dim_unions

    # 2-dim difference must NOT union (prevents Cartesian product)
    assert _group_single_dim_unions(["D.USD.EUR.SP00.A", "M.GBP.EUR.SP00.A"]) == []
    # 1-dim difference unions cleanly
    assert _group_single_dim_unions(
        ["D.USD.EUR.SP00.A", "D.GBP.EUR.SP00.A", "D.CHF.EUR.SP00.A"]
    ) == [
        ("D.USD+GBP+CHF.EUR.SP00.A", ["D.USD.EUR.SP00.A", "D.GBP.EUR.SP00.A", "D.CHF.EUR.SP00.A"])
    ]

    seen_paths: list[str] = []
    union_csv = (
        b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n"
        b"EXR.D.USD.EUR.SP00.A,D,2026-10-01,1.10\n"
        b"EXR.D.GBP.EUR.SP00.A,D,2026-10-01,0.85\n"
        b"EXR.D.CHF.EUR.SP00.A,D,2026-10-01,0.94\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if "USD+GBP+CHF" in request.url.path:
            return httpx.Response(200, content=union_csv, request=request)
        return httpx.Response(404, request=request)

    tr = Transport(
        min_interval_seconds=0.0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["ecb"], transport=tr)
    mcp = create_mcp_server(service=svc)

    sids = [
        "ecb:EXR:D.USD.EUR.SP00.A",
        "ecb:EXR:D.GBP.EUR.SP00.A",
        "ecb:EXR:D.CHF.EUR.SP00.A",
    ]

    async def run() -> None:
        async with Client(mcp) as client:
            r1 = await client.call_tool("cb_get_series", {"series_ids": sids, "last_n": 1})
            assert not r1.is_error
            assert r1.meta is not None
            cb1 = r1.meta["cbdata"]
            assert cb1["upstream_calls"] == 1
            assert cb1["cache_misses"] == 3
            assert cb1["cache_hits"] == 0
            assert len(seen_paths) == 1 and "USD+GBP+CHF" in seen_paths[0]
            assert r1.structured_content is not None
            vals = [s["observations"][-1]["value"] for s in r1.structured_content["series"]]
            assert vals == [1.10, 0.85, 0.94]

            # Warm repeat must hit cache for all 3 with 0 HTTP calls
            r2 = await client.call_tool("cb_get_series", {"series_ids": sids, "last_n": 1})
            assert r2.meta is not None
            assert r2.meta["cbdata"]["upstream_calls"] == 0
            assert r2.meta["cbdata"]["cache_hits"] == 3

    try:
        asyncio.run(run())
    finally:
        svc.close()


def test_compare_indicators_countries_filter_union_and_frequency(tmp_path: Path) -> None:
    """countries filter enables extended EU sovereigns via 1-call SDMX union without changing defaults."""
    import httpx

    from centralbank_data.indicators import CANONICAL_INDICATORS

    # Invariant: no duplicate countries in gov_yield_10y
    y10_countries = [m.country for m in CANONICAL_INDICATORS["gov_yield_10y"].members]
    assert len(y10_countries) == len(set(y10_countries))

    seen_paths: list[str] = []
    irs_union_csv = (
        b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n"
        b"IRS.M.FR.L.L40.CI.0000.EUR.N.Z,M,2026-10,3.15\n"
        b"IRS.M.IT.L.L40.CI.0000.EUR.N.Z,M,2026-10,3.55\n"
        b"IRS.M.CY.L.L40.CI.0000.EUR.N.Z,M,2026-10,4.04\n"
    )
    yc_csv = (
        b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nYC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y,B,2026-11-28,2.60\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if "FR+IT+CY" in request.url.path:
            return httpx.Response(200, content=irs_union_csv, request=request)
        if "/YC/" in request.url.path:
            return httpx.Response(200, content=yc_csv, request=request)
        return httpx.Response(404, request=request)

    tr = Transport(
        min_interval_seconds=0.0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["ecb"], transport=tr)
    mcp = create_mcp_server(service=svc)

    async def run() -> None:
        async with Client(mcp) as client:
            # Default providers=["ecb"] keeps exact 1 Euro Area entry
            r_def = await client.call_tool(
                "cb_compare_indicators", {"indicator": "gov_yield_10y", "providers": ["ecb"]}
            )
            assert r_def.structured_content is not None
            assert len(r_def.structured_content["entries"]) == 1
            assert r_def.structured_content["entries"][0]["country"] == "EA"
            assert r_def.structured_content["entries"][0]["frequency"] == "B"

            # countries=["FR","IT","CY"] batches into 1 union HTTP call & labels each country+freq
            r_ext = await client.call_tool(
                "cb_compare_indicators",
                {"indicator": "gov_yield_10y", "countries": ["FR", "IT", "CY"]},
            )
            assert r_ext.meta is not None
            assert r_ext.meta["cbdata"]["upstream_calls"] == 1
            assert r_ext.structured_content is not None
            entries = r_ext.structured_content["entries"]
            assert [(e["country"], e["frequency"], e["latest_value"]) for e in entries] == [
                ("FR", "M", 3.15),
                ("IT", "M", 3.55),
                ("CY", "M", 4.04),
            ]
            txt = getattr(r_ext.content[0], "text", "")
            assert "- FR (ecb, M):" in txt and "- CY (ecb, M):" in txt

    try:
        asyncio.run(run())
    finally:
        svc.close()


def test_search_series_include_latest_read_through_with_units(tmp_path: Path) -> None:
    """include_latest=True fetches top series hits read-through with unit, multiplier, and stale."""
    import httpx

    bsi_csv = (
        b"KEY,FREQ,TIME_PERIOD,OBS_VALUE,UNIT,UNIT_MULT\n"
        b"BSI.M.U2.Y.V.M30.X.1.U2.2300.Z01.E,M,2026-10,16500.5,EUR,6\n"
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if "/BSI/" in request.url.path:
            return httpx.Response(200, content=bsi_csv, request=request)
        return httpx.Response(404, request=request)

    tr = Transport(
        min_interval_seconds=0.0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(cache_dir=tmp_path, enabled_providers=["ecb"], transport=tr)
    mcp = create_mcp_server(service=svc)

    async def run() -> None:
        async with Client(mcp) as client:
            # Default include_latest=False: 0 HTTP calls
            q_m3 = "ecb:BSI:M.U2.Y.V.M30.X.1.U2.2300.Z01.E"
            r0 = await client.call_tool("cb_search_series", {"query": q_m3})
            assert len(calls) == 0
            assert r0.structured_content is not None
            assert "latest_value" not in r0.structured_content["hits"][0]

            # Opt-in include_latest=True: read-through with unit + ×10^6 multiplier
            r1 = await client.call_tool("cb_search_series", {"query": q_m3, "include_latest": True})
            assert len(calls) == 1
            assert r1.structured_content is not None
            hit = r1.structured_content["hits"][0]
            assert hit["latest_value"] == 16500.5
            assert hit["latest_period"] == "2026-10"
            assert hit["unit"] == "EUR"
            assert hit["unit_multiplier"] == 6
            assert hit["stale"] is False
            txt = getattr(r1.content[0], "text", "")
            assert "16500.5 million euros (2026-10)" in txt

    try:
        asyncio.run(run())
    finally:
        svc.close()


def test_revalidate_series_and_decoupled_cadence(tmp_path: Path) -> None:
    """revalidate_series sends conditional headers even when unexpired; cadence is decoupled."""
    import httpx

    from centralbank_data.revalidator import BackgroundRevalidator

    rev = BackgroundRevalidator(cache_dir=tmp_path)
    assert rev.interval_for("ecb", "D") == 1200.0
    assert rev.interval_for("bis", "D") == 1200.0
    assert rev.interval_for("boe", "D") == 6 * 3600 * 0.8

    clock_dt = [datetime.datetime(2026, 11, 1, 12, 0, tzinfo=datetime.UTC)]
    csv_body = b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nFM.D.U2.EUR.4F.KR.DFR.LEV,D,2026-10-01,2.5\n"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("if-none-match") == '"e1"':
            return httpx.Response(304, headers={"ETag": '"e1"'}, request=request)
        return httpx.Response(200, content=csv_body, headers={"ETag": '"e1"'}, request=request)

    tr = Transport(
        min_interval_seconds=0.0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb"],
        transport=tr,
        clock=lambda: clock_dt[0],
    )
    try:
        sid = "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"
        assert svc.revalidate_series(sid) == "200"
        # Only 20 min later (still well within 6h TTL), revalidate_series still checks via 304
        clock_dt[0] = datetime.datetime(2026, 11, 1, 12, 20, tzinfo=datetime.UTC)
        assert svc.revalidate_series(sid) == "304"
        s = svc.get_series(sid, last_n=1)
        assert s.fetched_at == "2026-11-01T12:20:00+00:00"
    finally:
        svc.close()
