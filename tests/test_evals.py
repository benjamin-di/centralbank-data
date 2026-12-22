"""10-task deterministic fixture evaluation suite verifying agent/SDK workflows."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastmcp import Client

from centralbank_data.mcp.server import create_mcp_server
from centralbank_data.service import CentralBankService
from tests.conftest import fixture_clock, make_ecb_fake_transport


def test_ten_task_fixture_eval_suite(tmp_path: Path) -> None:
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb"],
        transport=make_ecb_fake_transport(),
        clock=fixture_clock,
    )
    svc.sync_catalog("ecb")
    mcp = create_mcp_server(service=svc)

    async def run_evals() -> None:
        async with Client(mcp) as client:
            # Task 1: Discover enabled providers
            r1 = await client.call_tool("cb_list_providers", {})
            assert not r1.is_error and r1.structured_content["providers"][0]["provider"] == "ecb"

            # Task 2: Search EUR/USD by slash pair
            r2 = await client.call_tool("cb_search_series", {"query": "EUR/USD"})
            assert r2.structured_content["hits"][0]["id"] == "ecb:EXR:D.USD.EUR.SP00.A"

            # Task 3: Search Deposit Facility Rate
            r3 = await client.call_tool("cb_search_series", {"query": "Deposit Facility Rate"})
            assert r3.structured_content["hits"][0]["id"] == "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"

            # Task 4: Search HICP inflation
            r4 = await client.call_tool("cb_search_series", {"query": "HICP headline inflation"})
            assert any(
                h["id"] == "ecb:HICP:M.U2.N.000000.4D0.ANR" for h in r4.structured_content["hits"]
            )

            # Task 5: Describe EXR dimensions filtered to USD
            r5 = await client.call_tool(
                "cb_describe_dataset", {"dataset": "ecb:EXR", "code_filter": "USD"}
            )
            assert any(
                c["code"] == "USD" for d in r5.structured_content["dimensions"] for c in d["codes"]
            )

            # Task 6: Fetch ECB DFR with curated title
            r6 = await client.call_tool(
                "cb_get_series", {"series_ids": ["ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"]}
            )
            assert "Deposit Facility Rate" in r6.structured_content["series"][0]["title"]

            # Task 7: Fetch BSI M3 stock in detailed mode and verify UNIT_MULT=6 + OBS_STATUS=P
            r7 = await client.call_tool(
                "cb_get_series",
                {
                    "series_ids": ["ecb:BSI:M.U2.Y.V.M30.X.1.U2.2300.Z01.E"],
                    "response_format": "detailed",
                },
            )
            s7 = r7.structured_content["series"][0]
            assert s7["unit_multiplier"] == 6
            assert s7["observations"][-1]["status"] == "P"

            # Task 8: Fetch HICP headline and confirm 2026-10 = 4.0
            r8 = await client.call_tool(
                "cb_get_series", {"series_ids": ["ecb:HICP:M.U2.N.000000.4D0.ANR"]}
            )
            assert r8.structured_content["series"][0]["observations"][-1]["value"] == 4.0

            # Task 9: Reject wildcard key cleanly with invalid_argument
            r9 = await client.call_tool(
                "cb_get_series",
                {"series_ids": ["ecb:EXR:D..EUR.SP00.A"]},
                raise_on_error=False,
            )
            assert r9.is_error is True

            # Task 10: Run provider status check with live canary
            r10 = await client.call_tool("cb_status", {"check": True})
            assert r10.structured_content["providers"][0]["canary_ok"] is True

    asyncio.run(run_evals())
