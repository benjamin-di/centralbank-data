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
        [],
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

    asyncio.run(run())
