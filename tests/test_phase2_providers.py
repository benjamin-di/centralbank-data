"""Phase 2 offline contract tests: BoE IADB, 5 SDMX profiles (BIS, BBK, NB, ESTAT, NBB), compare."""

from __future__ import annotations

import asyncio
import datetime
import json
from pathlib import Path

import pytest
from fastmcp import Client

from centralbank_data.cli.main import main as cli_main
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.mcp.server import create_mcp_server
from centralbank_data.service import CentralBankService
from centralbank_data.transport import HttpResponse
from tests.conftest import ECB_FM_DFR_CSV, FakeTransport

BOE_RATE_CSV = (
    "SERIES,DESCRIPTION\n"
    "IUDBEDR,Official Bank Rate\n"
    "IUDSOIA,Daily Sterling overnight index average (SONIA) rate\n"
    "\n"
    "DATE,IUDBEDR,IUDSOIA\n"
    "25 Nov 2026,4.0,3.95\n"
    "26 Nov 2026,4.0,\n"
)

BOE_M4_CSV = (
    "SERIES,DESCRIPTION\n"
    "LPMAUYN,Monthly amounts outstanding of M4\n"
    "\n"
    "DATE,LPMAUYN\n"
    "30 Jun 2026,3100500\n"
)

BIS_DATAFLOW_JSON = json.dumps(
    {
        "data": {
            "dataflows": [
                {
                    "id": "WS_CBPOL",
                    "agencyID": "BIS",
                    "version": "1.0",
                    "name": {"en": "Central bank policy rates"},
                    "structure": "urn:sdmx:org.sdmx.infomodel.datastructure.DataStructure=BIS:BIS_CBPOL(1.0)",
                }
            ]
        }
    }
).encode("utf-8")

BIS_CBPOL_CSV = (
    "FREQ,REF_AREA,UNIT_MEASURE,UNIT_MULT,TITLE,TIME_PERIOD,OBS_VALUE,OBS_STATUS\n"
    "D,XM,368,0, Euro area policy rate,2026-11-24,2.5,A\n"
)

BBK_EXR_CSV = (
    "DATAFLOW,BBK_ID,BBK_STD_FREQ,TIME_PERIOD,OBS_VALUE,OBS_STATUS,BBK_UNIT,BBK_TITLE_ENG\n"
    "BBK:BBEX3(1.0),BBEX3.D.USD.EUR.BB.AC.000,D,2026-11-27,1.0957,,USD,EUR/USD\n"
    "BBK:BBEX3(1.0),BBEX3.D.USD.EUR.BB.AC.000,D,2026-11-28,.,K,USD,EUR/USD\n"
)

NB_POLICY_CSV = (
    "FREQ;Frequency;INSTRUMENT_TYPE;Instrument Type;TENOR;Tenor;UNIT_MEASURE;Unit of Measure;"
    "TIME_PERIOD;OBS_VALUE\n"
    "B;Business;KPRA;Key policy rate;SD;Policy rate;R;Rate;2026-11-25;4.5\n"
    "B;Business;KPRA;Key policy rate;SD;Policy rate;R;Rate;2026-11-26;4.5\n"
)

ESTAT_HICP_CSV = (
    "DATAFLOW,LAST UPDATE,freq,unit,coicop18,geo,TIME_PERIOD,OBS_VALUE,OBS_FLAG\n"
    "ESTAT:PRC_HICP_MINR(1.0),18/11/26 11:00:00,M,RCH_A,TOTAL,EA,2026-10,4.0,p\n"
)

NBB_DATAFLOW_XML = b"""<?xml version="1.0" encoding="utf-8"?>
<message:Structure xmlns:message="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
                   xmlns:structure="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
                   xmlns:common="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <message:Structures>
    <structure:Dataflows>
      <structure:Dataflow id="DF_EXR" agencyID="BE2" version="1.0">
        <common:Name xml:lang="en">Exchange rates</common:Name>
      </structure:Dataflow>
    </structure:Dataflows>
  </message:Structures>
</message:Structure>
"""

NBB_EXR_CSV = (
    "DATAFLOW,FREQ,EXR_CURRENCY,TIME_PERIOD,OBS_VALUE,OBS_STATUS,DECIMALS\n"
    "BE2:DF_EXR(1.0),D,USD,2026-11-27,1.0957,A,4\n"
)


class _Phase2Transport(FakeTransport):
    """Route on URL + query params for BoE and all 5 SDMX hubs."""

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
        self.calls.append((url, dict(headers or {}), dict(params or {})))
        p = params or {}
        if provider == "boe":
            code = p.get("SeriesCodes", "")
            if code == "IUDBEDR" or code == "IUDSOIA":
                return HttpResponse(
                    200, url, {"content-type": "application/csv"}, BOE_RATE_CSV.encode()
                )
            if code == "LPMAUYN":
                return HttpResponse(
                    200, url, {"content-type": "application/csv"}, BOE_M4_CSV.encode()
                )
            if code == "BADCODE":
                return HttpResponse(302, url, {"location": "ErrorPage.asp?ei=1131"}, b"")
        return super().get(
            url,
            provider=provider,
            allowed_hosts=allowed_hosts,
            headers=headers,
            params=params,
            max_bytes=max_bytes,
        )


def _make_phase2_transport() -> _Phase2Transport:
    return _Phase2Transport(
        {
            "/data/FM/D.U2.EUR.4F.KR.DFR.LEV": HttpResponse(
                200,
                "https://data-api.ecb.europa.eu/service/data/FM/D.U2.EUR.4F.KR.DFR.LEV",
                {},
                ECB_FM_DFR_CSV.encode(),
            ),
            "/structure/dataflow/BIS": HttpResponse(
                200, "https://stats.bis.org/api/v2/structure/dataflow/BIS", {}, BIS_DATAFLOW_JSON
            ),
            "/data/dataflow/BIS/WS_CBPOL/+/D.XM": HttpResponse(
                200,
                "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/+/D.XM",
                {},
                BIS_CBPOL_CSV.encode(),
            ),
            "/data/BBEX3/D.USD.EUR.BB.AC.000": HttpResponse(
                200,
                "https://api.statistiken.bundesbank.de/rest/data/BBEX3/D.USD.EUR.BB.AC.000",
                {},
                BBK_EXR_CSV.encode(),
            ),
            "/data/IR/B.KPRA.SD.R": HttpResponse(
                200,
                "https://data.norges-bank.no/api/data/IR/B.KPRA.SD.R",
                {},
                NB_POLICY_CSV.encode(),
            ),
            "/data/prc_hicp_minr/M.RCH_A.TOTAL.EA": HttpResponse(
                200,
                "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/prc_hicp_minr/M.RCH_A.TOTAL.EA",
                {},
                ESTAT_HICP_CSV.encode(),
            ),
            "/dataflow/BE2": HttpResponse(
                200, "https://nsidisseminate-stat.nbb.be/rest/dataflow/BE2", {}, NBB_DATAFLOW_XML
            ),
            "/data/BE2,DF_EXR/D.USD.EUR.SP00.A": HttpResponse(
                200,
                "https://nsidisseminate-stat.nbb.be/rest/data/BE2,DF_EXR/D.USD.EUR.SP00.A",
                {},
                NBB_EXR_CSV.encode(),
            ),
        }
    )


def test_boe_titles_blank_cells_monthly_dates_and_302_error_interception(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=_make_phase2_transport())

    # Curated title kept (it states units and direction) + blank trailing SONIA cell is None
    sonia = svc.get_series("boe:IADB:IUDSOIA")
    assert sonia.title == "Sterling Overnight Index Average (SONIA)"
    assert [(o.period, o.value) for o in sonia.observations] == [
        ("2026-11-25", 3.95),
        ("2026-11-26", None),
    ]

    # Monthly BoE series normalizes "30 Jun 2026" -> "2026-06"
    m4 = svc.get_series("boe:IADB:LPMAUYN")
    assert m4.observations[0].period == "2026-06"
    assert m4.observations[0].date == datetime.date(2026, 6, 30)

    # 302 -> ErrorPage.asp intercepted cleanly as NOT_FOUND (never parses HTML)
    with pytest.raises(CentralBankError) as exc_info:
        svc.get_series("boe:IADB:BADCODE")
    assert exc_info.value.code == ErrorCode.NOT_FOUND


def test_five_sdmx_dialect_profiles_and_estat_lazy_guard(tmp_path: Path) -> None:
    transport = _make_phase2_transport()
    svc = CentralBankService(cache_dir=tmp_path, transport=transport)

    # BIS JSON dataflow + numeric UNIT_MEASURE=368 resolution
    bis_count, _ = svc.sync_catalog("bis")
    assert bis_count == 1
    bis_pol = svc.get_series("bis:WS_CBPOL:D.XM")
    assert bis_pol.unit == "Per cent per year"
    assert bis_pol.observations[0].value == 2.5

    # BBK "." missing weekend value -> None with status="K" + pinned Accept-Language: en
    bbk_exr = svc.get_series("bbk:BBEX3:D.USD.EUR.BB.AC.000")
    assert [(o.period, o.value, o.status) for o in bbk_exr.observations] == [
        ("2026-11-27", 1.0957, None),
        ("2026-11-28", None, "K"),
    ]
    bbk_hdrs = next(h for u, h, _ in transport.calls if "BBEX3" in u)
    assert bbk_hdrs.get("Accept-Language") == "en"

    # NB semicolon interleaved CSV
    nb_pol = svc.get_series("nb:IR:B.KPRA.SD.R")
    assert nb_pol.observations[-1].value == 4.5

    # Eurostat lazy_catalog=True never auto-syncs on describe_dataset; prc_hicp_minr parses OBS_FLAG
    with pytest.raises(CentralBankError) as exc_estat:
        svc.describe_dataset("estat:prc_hicp_minr")
    assert exc_estat.value.code == ErrorCode.NOT_FOUND
    estat_hicp = svc.get_series("estat:prc_hicp_minr:M.RCH_A.TOTAL.EA")
    assert estat_hicp.observations[0].value == 4.0
    assert estat_hicp.observations[0].status == "p"

    # NBB new host BE2 dataflows + SDMX-CSV
    nbb_count, _ = svc.sync_catalog("nbb")
    assert nbb_count == 1
    nbb_exr = svc.get_series("nbb:DF_EXR:D.USD.EUR.SP00.A")
    assert nbb_exr.observations[0].value == 1.0957


@pytest.mark.surface("sdk:CentralBankService.compare_indicators")
@pytest.mark.surface("cli:compare")
@pytest.mark.surface("mcp:cb_compare_indicators")
def test_compare_indicators_step_fill_and_partial_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    transport = _make_phase2_transport()
    # Force NB to fail so we prove partial-failure resilience (1 failing bank never fails call)
    transport._routes["/data/IR/B.KPRA.SD.R"] = CentralBankError(
        ErrorCode.PROVIDER_UNAVAILABLE, "nb down"
    )
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb", "boe", "bis", "nb"],
        transport=transport,
    )

    # SDK step-fill as_of=2026-11-29 (BoE latest 2026-11-26 = 4.0, BIS 2026-11-24 = 2.5, ECB 2026-11-29 = 2.5)
    cmp = svc.compare_indicators("policy_rate", as_of="2026-11-29")
    by_p = {e.provider: e for e in cmp.entries}
    assert by_p["ecb"].ok and by_p["ecb"].as_of_value == 2.5
    assert (
        by_p["boe"].ok
        and by_p["boe"].as_of_value == 4.0
        and by_p["boe"].as_of_period == "2026-11-26"
    )
    assert (
        by_p["bis"].ok
        and by_p["bis"].as_of_value == 2.5
        and by_p["bis"].as_of_period == "2026-11-24"
    )
    assert by_p["nb"].ok is False and by_p["nb"].error is not None
    assert by_p["nb"].error["code"] == "provider_unavailable"

    # CLI compare
    rc = cli_main(
        ["compare", "policy_rate", "--as-of", "2026-11-29", "--format", "json"], service=svc
    )
    cap = capsys.readouterr()
    assert rc == 0 and cap.err == ""
    assert json.loads(cap.out)["indicator"] == "policy_rate"

    # MCP cb_compare_indicators
    mcp = create_mcp_server(service=svc)

    async def run_mcp() -> None:
        async with Client(mcp) as client:
            res = await client.call_tool(
                "cb_compare_indicators",
                {"indicator": "policy_rate", "as_of": "2026-11-29"},
            )
            assert not res.is_error
            assert res.structured_content["indicator"] == "policy_rate"
            assert len(res.structured_content["entries"]) == 4

    asyncio.run(run_mcp())
