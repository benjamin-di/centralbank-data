"""Deterministic end-to-end tests across real TCP Streamable HTTP, stdio subprocess, and CLI."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.mcp.server import build_http_app, create_mcp_server
from centralbank_data.service import CentralBankService
from tests.conftest import make_ecb_fake_transport

REPO_ROOT = Path(__file__).resolve().parents[1]


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _surface_mcp_tools() -> list[str]:
    manifest = json.loads((REPO_ROOT / "surface.json").read_text(encoding="utf-8"))
    return sorted(s.removeprefix("mcp:") for s in manifest["surfaces"] if s.startswith("mcp:"))


def _bin_path(name: str) -> str:
    candidate = Path(sys.executable).parent / name
    assert candidate.exists(), f"Expected installed console script at {candidate}"
    return str(candidate)


def test_e2e_streamable_http_mcp_real_tcp_wire(tmp_path: Path) -> None:
    """Real TCP uvicorn Streamable HTTP E2E: auth/host/origin/cap + all 6 tools + cache reuse."""
    fake_transport = make_ecb_fake_transport()
    # Force BoE to fail so cb_compare_indicators exercises partial-failure resilience over wire.
    fake_transport._routes["boe.co.uk"] = CentralBankError(
        ErrorCode.PROVIDER_UNAVAILABLE, "simulated BoE outage"
    )
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb", "boe"],
        transport=fake_transport,
    )
    mcp = create_mcp_server(service=svc)
    token = "e2e-synthetic-bearer-token-0123456789abcdef"
    app = build_http_app(mcp, bearer_tokens=[token], allowed_hosts=["127.0.0.1", "localhost"])

    port = _free_local_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=0.5)
            if r.status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    else:
        server.should_exit = True
        pytest.fail("Real TCP Streamable HTTP MCP server did not become healthy within 10s")

    try:
        # 1. HTTP security boundaries over real TCP
        with httpx.Client(base_url=base_url, timeout=5.0) as raw:
            assert raw.get("/health").json() == {"status": "ok"}
            assert (
                raw.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code
                == 401
            )
            assert (
                raw.post(
                    "/mcp",
                    headers={"Authorization": "Bearer wrong-token-000000000000000000000000"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                ).status_code
                == 401
            )
            assert (
                raw.post(
                    "/mcp",
                    headers={"Host": "evil.example", "Authorization": f"Bearer {token}"},
                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                ).status_code
                == 403
            )
            assert (
                raw.post(
                    "/mcp",
                    headers={
                        "Origin": "https://evil.example",
                        "Authorization": f"Bearer {token}",
                    },
                    json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                ).status_code
                == 403
            )
            assert (
                raw.post(
                    "/mcp",
                    headers={"Authorization": f"Bearer {token}"},
                    content=b"x" * (1024 * 1024 + 16),
                ).status_code
                == 413
            )

        # 2. Full MCP Streamable HTTP wire session over real TCP
        async def run_wire_session() -> None:
            http_transport = StreamableHttpTransport(
                url=f"{base_url}/mcp",
                headers={"Authorization": f"Bearer {token}"},
            )
            async with Client(http_transport) as client:
                tools = list(await client.list_tools())
                assert sorted(t.name for t in tools) == _surface_mcp_tools()
                for t in tools:
                    assert t.annotations is not None
                    assert t.annotations.read_only_hint is True

                r_prov = await client.call_tool("cb_list_providers", {})
                assert not r_prov.is_error
                assert [p["provider"] for p in r_prov.structured_content["providers"]] == [
                    "boe",
                    "ecb",
                ]

                r_search = await client.call_tool("cb_search_series", {"query": "EUR/USD"})
                assert not r_search.is_error
                assert r_search.structured_content["hits"][0]["id"] == "ecb:EXR:D.USD.EUR.SP00.A"

                r_desc = await client.call_tool(
                    "cb_describe_dataset", {"dataset": "ecb:EXR", "limit": 2}
                )
                assert not r_desc.is_error
                assert r_desc.structured_content["next_cursor"] == "offset:2"

                # First cb_get_series hits fake upstream; second hits SQLite WAL cache (0 new calls)
                calls_before = len(fake_transport.calls)
                r_get1 = await client.call_tool(
                    "cb_get_series",
                    {
                        "series_ids": ["ecb:EXR:D.USD.EUR.SP00.A"],
                        "response_format": "detailed",
                    },
                )
                assert not r_get1.is_error
                assert r_get1.structured_content["series"][0]["ok"] is True
                calls_after_first = len(fake_transport.calls)
                assert calls_after_first > calls_before

                r_get2 = await client.call_tool(
                    "cb_get_series",
                    {"series_ids": ["ecb:EXR:D.USD.EUR.SP00.A"]},
                )
                assert not r_get2.is_error
                assert len(fake_transport.calls) == calls_after_first

                # All-error call must return isError=True and NO structuredContent over real HTTP
                r_err = await client.call_tool(
                    "cb_get_series",
                    {"series_ids": ["ecb:EXR:D.ZZZ.EUR.SP00.A"]},
                    raise_on_error=False,
                )
                assert r_err.is_error is True
                assert r_err.structured_content is None
                err_env = json.loads(r_err.content[0].text)
                assert err_env["error"]["code"] == "not_found"

                # Cross-bank compare: ECB succeeds, BoE fails cleanly without failing the call
                r_cmp = await client.call_tool(
                    "cb_compare_indicators",
                    {"indicator": "policy_rate", "providers": ["ecb", "boe"]},
                )
                assert not r_cmp.is_error
                by_p = {e["provider"]: e for e in r_cmp.structured_content["entries"]}
                assert by_p["ecb"]["ok"] is True
                assert by_p["boe"]["ok"] is False

                r_status = await client.call_tool("cb_status", {"check": False})
                assert not r_status.is_error
                assert all(
                    p["breaker_open"] is False for p in r_status.structured_content["providers"]
                )

        asyncio.run(run_wire_session())
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        svc.close()


def test_e2e_stdio_mcp_real_subprocess(tmp_path: Path) -> None:
    """Real OS subprocess E2E over stdin/stdout pipes using the installed centralbank-data-mcp."""
    mcp_bin = _bin_path("centralbank-data-mcp")

    async def run_stdio() -> None:
        transport = StdioTransport(
            command=mcp_bin,
            args=["--transport", "stdio", "--cache-dir", str(tmp_path)],
        )
        async with Client(transport) as client:
            tools = list(await client.list_tools())
            assert sorted(t.name for t in tools) == _surface_mcp_tools()

            r_prov = await client.call_tool("cb_list_providers", {})
            assert not r_prov.is_error
            providers = [p["provider"] for p in r_prov.structured_content["providers"]]
            assert len(providers) == 12
            assert {"ecb", "boe", "snb", "riksbank", "nationalbanken"}.issubset(providers)

            r_search = await client.call_tool("cb_search_series", {"query": "SARON"})
            assert not r_search.is_error
            assert any(
                h["id"] == "snb:snbgwdzid:D0=SARON" for h in r_search.structured_content["hits"]
            )

            r_status = await client.call_tool("cb_status", {"check": False})
            assert not r_status.is_error
            assert len(r_status.structured_content["providers"]) == 12
            assert all(p["breaker_open"] is False for p in r_status.structured_content["providers"])

    asyncio.run(run_stdio())


def test_e2e_cli_real_subprocess_and_cross_process_cache(tmp_path: Path) -> None:
    """Real cbdata console script subprocess E2E: JSON/CSV stdout purity, exit codes, WAL persistence."""
    cli_bin = _bin_path("cbdata")

    # 1. providers JSON -> exit 0, empty stderr, all 10 providers
    p1 = subprocess.run(
        [cli_bin, "--cache-dir", str(tmp_path), "providers", "--format", "json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert p1.returncode == 0, p1.stderr
    assert p1.stderr == ""
    prov_payload: list[dict[str, Any]] = json.loads(p1.stdout)
    assert len(prov_payload) == 12

    # 2. search FTS5 across seeded catalog -> exit 0, empty stderr
    p2 = subprocess.run(
        [cli_bin, "--cache-dir", str(tmp_path), "search", "policy rate", "--format", "json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert p2.returncode == 0, p2.stderr
    assert p2.stderr == ""
    hits = json.loads(p2.stdout)
    assert any(h["provider"] == "snb" for h in hits)
    assert any(h["provider"] == "riksbank" for h in hits)

    # 3. Invalid ID -> non-zero exit code, stdout empty, structured error JSON on stderr
    p3 = subprocess.run(
        [cli_bin, "--cache-dir", str(tmp_path), "fetch", "not-a-valid-id", "--format", "json"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert p3.returncode == 2
    assert p3.stdout == ""
    assert "[invalid_argument]" in p3.stderr

    # 4. Cross-process SQLite WAL persistence: warm cache in-process, read via fresh cbdata subprocess
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    try:
        svc.get_series("ecb:EXR:D.USD.EUR.SP00.A")
    finally:
        svc.close()

    p4 = subprocess.run(
        [
            cli_bin,
            "--cache-dir",
            str(tmp_path),
            "fetch",
            "ecb:EXR:D.USD.EUR.SP00.A",
            "--format",
            "csv",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert p4.returncode == 0, p4.stderr
    # The recorded fixture ends in November 2026, so the CLI must say the data is old
    assert "newest value is" in p4.stderr
    lines = [line.strip() for line in p4.stdout.splitlines() if line.strip()]
    assert lines[0] == "series_id,period,date,value,status"
    assert len(lines) >= 2


def test_e2e_30_complex_agent_queries_over_mcp(tmp_path: Path) -> None:
    """30-query complex agent-navigation E2E over FastMCP covering all 4 v0.3.2 fixes."""
    from fastmcp.exceptions import ToolError

    from centralbank_data.transport import HttpResponse

    ecb_dataflows = b"""<?xml version="1.0" encoding="UTF-8"?>
<mes:Structure xmlns:mes="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
               xmlns:str="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
               xmlns:com="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <mes:Structures><str:Dataflows>
    <str:Dataflow id="EXR" agencyID="ECB" version="1.0">
      <com:Name xml:lang="en">Exchange Rates</com:Name>
      <str:Structure><Ref id="ECB_EXR1" agencyID="ECB" class="DataStructure"/></str:Structure>
    </str:Dataflow>
    <str:Dataflow id="HICP" agencyID="ECB" version="1.0">
      <com:Name xml:lang="en">Harmonised Index of Consumer Prices</com:Name>
      <str:Structure><Ref id="ECB_HICP1" agencyID="ECB" class="DataStructure"/></str:Structure>
    </str:Dataflow>
    <str:Dataflow id="YC" agencyID="ECB" version="1.0">
      <com:Name xml:lang="en">Euro area yield curves</com:Name>
      <str:Structure><Ref id="ECB_FMD2" agencyID="ECB" class="DataStructure"/></str:Structure>
    </str:Dataflow>
    <str:Dataflow id="LCI" agencyID="ECB" version="1.0">
      <com:Name xml:lang="en">Labour Cost Indices</com:Name>
      <str:Structure><Ref id="ECB_LCI1" agencyID="ECB" class="DataStructure"/></str:Structure>
    </str:Dataflow>
    <str:Dataflow id="MIR" agencyID="ECB" version="1.0">
      <com:Name xml:lang="en">MFI Interest Rate Statistics household mortgage</com:Name>
      <str:Structure><Ref id="ECB_MIR1" agencyID="ECB" class="DataStructure"/></str:Structure>
    </str:Dataflow>
  </str:Dataflows></mes:Structures>
</mes:Structure>"""

    ecb_exr_dsd = b"""<?xml version="1.0" encoding="UTF-8"?>
<mes:Structure xmlns:mes="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
               xmlns:str="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
               xmlns:com="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <mes:Structures>
    <str:Codelists>
      <str:Codelist id="CL_FREQ" agencyID="ECB">
        <str:Code id="D"><com:Name xml:lang="en">Daily</com:Name></str:Code>
      </str:Codelist>
      <str:Codelist id="CL_CURRENCY" agencyID="ECB">
        <str:Code id="AED"><com:Name xml:lang="en">UAE dirham</com:Name></str:Code>
        <str:Code id="CHF"><com:Name xml:lang="en">Swiss franc</com:Name></str:Code>
        <str:Code id="CNY"><com:Name xml:lang="en">Chinese yuan renminbi</com:Name></str:Code>
        <str:Code id="GBP"><com:Name xml:lang="en">UK pound sterling</com:Name></str:Code>
        <str:Code id="JPY"><com:Name xml:lang="en">Japanese yen</com:Name></str:Code>
        <str:Code id="USD"><com:Name xml:lang="en">US dollar</com:Name></str:Code>
      </str:Codelist>
    </str:Codelists>
    <str:DataStructures>
      <str:DataStructure id="ECB_EXR1" agencyID="ECB">
        <str:DataStructureComponents><str:DimensionList>
          <str:Dimension id="FREQ" position="1"><str:LocalRepresentation><str:Enumeration><Ref id="CL_FREQ" class="Codelist"/></str:Enumeration></str:LocalRepresentation></str:Dimension>
          <str:Dimension id="CURRENCY" position="2"><str:LocalRepresentation><str:Enumeration><Ref id="CL_CURRENCY" class="Codelist"/></str:Enumeration></str:LocalRepresentation></str:Dimension>
        </str:DimensionList></str:DataStructureComponents>
      </str:DataStructure>
    </str:DataStructures>
  </mes:Structures>
</mes:Structure>"""

    ecb_fmd2_none = b"""<?xml version="1.0" encoding="UTF-8"?>
<mes:Structure xmlns:mes="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
               xmlns:str="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure">
  <mes:Structures><str:DataStructures>
    <str:DataStructure id="ECB_FMD2" agencyID="ECB">
      <str:DataStructureComponents><str:DimensionList>
        <str:Dimension id="FREQ" position="1"><str:LocalRepresentation><str:Enumeration><Ref id="CL_FREQ" class="Codelist"/></str:Enumeration></str:LocalRepresentation></str:Dimension>
        <str:Dimension id="DATA_TYPE_FM" position="2"><str:LocalRepresentation><str:Enumeration><Ref id="CL_DATA_TYPE_FM" class="Codelist"/></str:Enumeration></str:LocalRepresentation></str:Dimension>
      </str:DimensionList></str:DataStructureComponents>
    </str:DataStructure>
  </str:DataStructures></mes:Structures>
</mes:Structure>"""

    bis_dataflows = json.dumps(
        {
            "data": {
                "dataflows": [
                    {
                        "id": "WS_CBPOL",
                        "agencyID": "BIS",
                        "version": "1.0",
                        "name": "Central bank policy rates",
                        "structure": "urn:sdmx:org.sdmx.infomodel.datastructure.DataStructure=BIS:BIS_CBPOL(1.0)",
                    }
                ]
            }
        }
    ).encode()

    bis_dsd_json = json.dumps(
        {
            "data": {
                "codelists": [
                    {"id": "CL_FREQ", "codes": [{"id": "D", "names": {"en": "Daily"}}]},
                    {
                        "id": "CL_BIS_GL_REF_AREA",
                        "codes": [
                            {"id": "JP", "names": {"en": "Japan"}},
                            {"id": "US", "names": {"en": "United States"}},
                            {"id": "XM", "names": {"en": "Euro area"}},
                        ],
                    },
                ],
                "conceptSchemes": [
                    {
                        "id": "CS",
                        "concepts": [
                            {"id": "FREQ", "names": {"en": "Frequency"}},
                            {"id": "REF_AREA", "names": {"en": "Reference area"}},
                        ],
                    }
                ],
                "dataStructures": [
                    {
                        "id": "BIS_CBPOL",
                        "dataStructureComponents": {
                            "dimensionList": {
                                "dimensions": [
                                    {
                                        "position": 1,
                                        "id": "FREQ",
                                        "localRepresentation": {
                                            "enumeration": "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=BIS:CL_FREQ(1.0)"
                                        },
                                        "conceptIdentity": "urn:sdmx:org.sdmx.infomodel.conceptscheme.Concept=BIS:CS(1.0).FREQ",
                                    },
                                    {
                                        "position": 2,
                                        "id": "REF_AREA",
                                        "localRepresentation": {
                                            "enumeration": "urn:sdmx:org.sdmx.infomodel.codelist.Codelist=BIS:CL_BIS_GL_REF_AREA(1.0)"
                                        },
                                        "conceptIdentity": "urn:sdmx:org.sdmx.infomodel.conceptscheme.Concept=BIS:CS(1.0).REF_AREA",
                                    },
                                ]
                            }
                        },
                    }
                ],
            }
        }
    ).encode()

    estat_allstubs = b"""<?xml version="1.0" encoding="UTF-8"?>
<m:Structure xmlns:m="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
             xmlns:s="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
             xmlns:c="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <m:Structures><s:Dataflows>
    <s:Dataflow id="UNE_RT_M" agencyID="ESTAT" version="1.0"><c:Name xml:lang="en">Unemployment rate by sex and age - monthly data</c:Name></s:Dataflow>
    <s:Dataflow id="TIPSHO40" agencyID="ESTAT" version="1.0"><c:Name xml:lang="en">House price index - quarterly data</c:Name></s:Dataflow>
    <s:Dataflow id="GOV_10DD_EDPT1" agencyID="ESTAT" version="1.0"><c:Name xml:lang="en">Government deficit/surplus, debt and associated data</c:Name></s:Dataflow>
    <s:Dataflow id="ENPE_MON_RES" agencyID="ESTAT" version="1.0"><c:Name xml:lang="en">Money supply and official reserves</c:Name></s:Dataflow>
    <s:Dataflow id="BOP_C6_Q" agencyID="ESTAT" version="1.0"><c:Name xml:lang="en">Balance of payments by country</c:Name></s:Dataflow>
    <s:Dataflow id="EI_BSCO_M" agencyID="ESTAT" version="1.0"><c:Name xml:lang="en">Consumer confidence indicator</c:Name></s:Dataflow>
    <s:Dataflow id="TEIIS200" agencyID="ESTAT" version="1.0"><c:Name xml:lang="en">Retail trade turnover - total</c:Name></s:Dataflow>
  </s:Dataflows></m:Structures>
</m:Structure>"""

    estat_une_single = b"""<?xml version="1.0" encoding="UTF-8"?>
<m:Structure xmlns:m="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
             xmlns:s="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
             xmlns:c="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <m:Structures><s:Dataflows>
    <s:Dataflow id="UNE_RT_M" agencyID="ESTAT" version="1.0">
      <c:Name xml:lang="en">Unemployment rate by sex and age - monthly data</c:Name>
      <s:Structure><Ref id="UNE_RT_M" agencyID="ESTAT" class="DataStructure"/></s:Structure>
    </s:Dataflow>
  </s:Dataflows></m:Structures>
</m:Structure>"""

    estat_une_dsd = b"""<?xml version="1.0" encoding="UTF-8"?>
<m:Structure xmlns:m="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
             xmlns:s="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
             xmlns:c="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <m:Structures>
    <s:Codelists><s:Codelist id="CL_GEO" agencyID="ESTAT">
      <s:Code id="EA20"><c:Name xml:lang="en">Euro area - 20 countries</c:Name></s:Code>
    </s:Codelist></s:Codelists>
    <s:DataStructures><s:DataStructure id="UNE_RT_M" agencyID="ESTAT">
      <s:DataStructureComponents><s:DimensionList>
        <s:Dimension id="geo" position="1"><s:LocalRepresentation><s:Enumeration><Ref id="CL_GEO" class="Codelist"/></s:Enumeration></s:LocalRepresentation></s:Dimension>
      </s:DimensionList></s:DataStructureComponents>
    </s:DataStructure></s:DataStructures>
  </m:Structures>
</m:Structure>"""

    nbb_dataflows = b"""<?xml version="1.0" encoding="UTF-8"?>
<mes:Structure xmlns:mes="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"
               xmlns:str="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"
               xmlns:com="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">
  <mes:Structures><str:Dataflows>
    <str:Dataflow id="DF_EXR" agencyID="BE2" version="1.0">
      <com:Name xml:lang="en">Belgium Exchange Rates</com:Name>
      <str:Structure><Ref id="DSD_EXR" agencyID="BE2" class="DataStructure"/></str:Structure>
    </str:Dataflow>
  </str:Dataflows></mes:Structures>
</mes:Structure>"""

    class _ComplexFakeTransport:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, str], dict[str, str]]] = []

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
            hdrs = dict(headers or {})
            prms = dict(params or {})
            self.calls.append((url, hdrs, prms))

            # NBB: enforce Accept header precedence (reject data+csv on structure endpoints)
            if "nbb.be/rest/dataflow/BE2" in url:
                if "xml" not in hdrs.get("Accept", ""):
                    return HttpResponse(200, url, {}, b"<html><body>Wrong Accept</body></html>")
                return HttpResponse(200, url, {}, nbb_dataflows)
            if "nbb.be/rest/datastructure/BE2/DSD_EXR" in url:
                assert "xml" in hdrs.get("Accept", "")
                return HttpResponse(200, url, {}, ecb_exr_dsd)
            if "nbb.be/rest/data/BE2,DF_EXR/D.USD.EUR.SP00.A" in url:
                return HttpResponse(
                    200, url, {}, b"FREQ,TIME_PERIOD,OBS_VALUE\nD,2026-11-27,1.0957\n"
                )

            # ECB
            if "ecb.europa.eu/service/dataflow/all" in url:
                return HttpResponse(200, url, {}, ecb_dataflows)
            if "ecb.europa.eu/service/datastructure/ECB/ECB_EXR1" in url:
                return HttpResponse(200, url, {}, ecb_exr_dsd)
            if "ecb.europa.eu/service/datastructure/ECB/ECB_HICP1" in url:
                return HttpResponse(200, url, {}, ecb_exr_dsd)
            if "ecb.europa.eu/service/datastructure/ECB/ECB_FMD2" in url:
                if prms.get("references") == "children":
                    raise CentralBankError(ErrorCode.RESPONSE_TOO_LARGE, "23.2 MB exceeds 20 MB")
                return HttpResponse(200, url, {}, ecb_fmd2_none)
            if "ecb.europa.eu/service/data/EXR/D.JPY.EUR.SP00.A" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nEXR.D.JPY.EUR.SP00.A,D,2026-11-27,174.81\n",
                )
            if "ecb.europa.eu/service/data/EXR/D.CNY.EUR.SP00.A" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nEXR.D.CNY.EUR.SP00.A,D,2026-11-27,7.2912\n",
                )
            if "ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nEXR.D.USD.EUR.SP00.A,D,2026-11-27,1.0957\n",
                )
            if "ecb.europa.eu/service/data/HICP/M.IT.N.000000.4D0.ANR" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nHICP.M.IT.N.000000.4D0.ANR,M,2026-10,5.6\n",
                )
            if "ecb.europa.eu/service/data/HICP/M.ES.N.000000.4D0.ANR" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nHICP.M.ES.N.000000.4D0.ANR,M,2026-10,4.9\n",
                )
            if "ecb.europa.eu/service/data/YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\nYC.B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y,B,2026-11-26,3.03\n",
                )
            if "ecb.europa.eu/service/data/FM/D.U2.EUR.4F.KR.DFR.LEV" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"KEY,FREQ,TIME_PERIOD,OBS_VALUE\n"
                    b"FM.D.U2.EUR.4F.KR.DFR.LEV,D,2025-06-11,2.0\n"
                    b"FM.D.U2.EUR.4F.KR.DFR.LEV,D,2026-09-16,2.5\n",
                )

            # BIS
            if url.endswith("/structure/dataflow/BIS"):
                return HttpResponse(200, url, {}, bis_dataflows)
            if "stats.bis.org/api/v2/structure/datastructure/BIS/BIS_CBPOL" in url:
                return HttpResponse(200, url, {}, bis_dsd_json)
            if "stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D.US" in url:
                return HttpResponse(
                    200, url, {}, b"FREQ,TIME_PERIOD,OBS_VALUE\nD,2026-11-24,3.875\n"
                )
            if "stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D.JP" in url:
                if "lastNObservations" not in prms and "startPeriod" not in prms:
                    raise CentralBankError(ErrorCode.RESPONSE_TOO_LARGE, "D.JP unwindowed > 20 MB")
                return HttpResponse(
                    200, url, {}, b"FREQ,TIME_PERIOD,OBS_VALUE\nD,2026-11-24,1.25\n"
                )
            if "stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D.XM" in url:
                return HttpResponse(
                    200,
                    url,
                    {},
                    b"FREQ,TIME_PERIOD,OBS_VALUE\nD,2025-06-11,2.0\nD,2026-11-24,2.5\n",
                )

            # ESTAT
            if "eurostat/api/dissemination/sdmx/2.1/dataflow/ESTAT?detail=allstubs" in url:
                return HttpResponse(200, url, {}, estat_allstubs)
            if "eurostat/api/dissemination/sdmx/2.1/dataflow/ESTAT/UNE_RT_M" in url:
                return HttpResponse(200, url, {}, estat_une_single)
            if "eurostat/api/dissemination/sdmx/2.1/datastructure/ESTAT/UNE_RT_M" in url:
                return HttpResponse(200, url, {}, estat_une_dsd)
            if "eurostat/api/dissemination/sdmx/2.1/data/UNE_RT_M/M.SA.TOTAL.PC_ACT.T.EA20" in url:
                return HttpResponse(200, url, {}, b"freq,TIME_PERIOD,OBS_VALUE\nM,2026-10,6.3\n")

            raise CentralBankError(ErrorCode.NOT_FOUND, f"No fake route for {url}")

    transport = _ComplexFakeTransport()
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb", "bis", "estat", "nbb"],
        transport=transport,  # type: ignore[arg-type]
    )
    # Sync all 4 provider catalogs (exercises NBB Accept fix + BIS non-allstubs + ESTAT allstubs)
    for prov in ("ecb", "bis", "estat", "nbb"):
        count, _ = svc.sync_catalog(prov)
        assert count >= 1

    mcp = create_mcp_server(service=svc)

    async def run_30() -> None:
        async with Client(mcp) as client:
            # Queries 1-10: Free-form macro discovery across synced catalogs + curated seeds
            freeform_queries = [
                "unemployment rate",
                "house price index",
                "government debt",
                "household mortgage",
                "money supply",
                "balance of payments",
                "consumer confidence",
                "retail trade",
                "yield curve",
                "labour cost",
            ]
            for q in freeform_queries:
                r = (
                    await client.call_tool("cb_search_series", {"query": q, "limit": 5})
                ).structured_content
                assert r is not None and r["count"] >= 1, f"Free-form query failed: {q}"

            # Queries 11-20: Multi-step agent navigation (search -> describe -> unseeded get_series)
            # 11-12: ECB FX unseeded currencies
            d_jpy = (
                await client.call_tool(
                    "cb_describe_dataset", {"dataset": "ecb:EXR", "code_filter": "JPY"}
                )
            ).structured_content
            assert d_jpy is not None and any(
                c["code"] == "JPY" for d in d_jpy["dimensions"] for c in d["codes"]
            )
            g_jpy = (
                await client.call_tool(
                    "cb_get_series", {"series_ids": ["ecb:EXR:D.JPY.EUR.SP00.A"], "last_n": 2}
                )
            ).structured_content
            assert g_jpy is not None and g_jpy["series"][0]["observations"][-1]["value"] == 174.81

            d_cny = (
                await client.call_tool(
                    "cb_describe_dataset", {"dataset": "ecb:EXR", "code_filter": "CNY"}
                )
            ).structured_content
            assert d_cny is not None and any(
                c["code"] == "CNY" for d in d_cny["dimensions"] for c in d["codes"]
            )
            g_cny = (
                await client.call_tool(
                    "cb_get_series", {"series_ids": ["ecb:EXR:D.CNY.EUR.SP00.A"], "last_n": 2}
                )
            ).structured_content
            assert g_cny is not None and g_cny["series"][0]["observations"][-1]["value"] == 7.2912

            # 13-14: ECB HICP unseeded countries
            g_it = (
                await client.call_tool(
                    "cb_get_series", {"series_ids": ["ecb:HICP:M.IT.N.000000.4D0.ANR"], "last_n": 2}
                )
            ).structured_content
            assert g_it is not None and g_it["series"][0]["observations"][-1]["value"] == 5.6
            g_es = (
                await client.call_tool(
                    "cb_get_series", {"series_ids": ["ecb:HICP:M.ES.N.000000.4D0.ANR"], "last_n": 2}
                )
            ).structured_content
            assert g_es is not None and g_es["series"][0]["observations"][-1]["value"] == 4.9

            # 15: ECB YC (ECB_FMD2 > 20MB -> references=none fallback!) + 2Y yield fetch
            d_yc = (
                await client.call_tool("cb_describe_dataset", {"dataset": "ecb:YC"})
            ).structured_content
            assert d_yc is not None and len(d_yc["dimensions"]) == 2
            g_yc = (
                await client.call_tool(
                    "cb_get_series",
                    {"series_ids": ["ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_2Y"], "last_n": 2},
                )
            ).structured_content
            assert g_yc is not None and g_yc["series"][0]["observations"][-1]["value"] == 3.03

            # 16: BIS SDMX-JSON 2.0 DSD + US policy rate
            d_bis = (
                await client.call_tool(
                    "cb_describe_dataset", {"dataset": "bis:WS_CBPOL", "code_filter": "US"}
                )
            ).structured_content
            assert d_bis is not None and any(
                c["code"] == "US" for d in d_bis["dimensions"] for c in d["codes"]
            )
            g_us = (
                await client.call_tool(
                    "cb_get_series", {"series_ids": ["bis:WS_CBPOL:D.US"], "last_n": 2}
                )
            ).structured_content
            assert g_us is not None and g_us["series"][0]["observations"][-1]["value"] == 3.875

            # 17: BIS D.JP RESPONSE_TOO_LARGE -> bounded last_n fallback (and must not poison cache)
            g_jp = (
                await client.call_tool(
                    "cb_get_series", {"series_ids": ["bis:WS_CBPOL:D.JP"], "last_n": 3}
                )
            ).structured_content
            assert g_jp is not None and g_jp["series"][0]["observations"][-1]["value"] == 1.25
            assert svc._cache.get_series("bis:WS_CBPOL:D.JP") is None

            # 18: ESTAT case-insensitive lookup (`estat:une_rt_m`) + lazy DSD resolution + fetch
            d_est = (
                await client.call_tool(
                    "cb_describe_dataset", {"dataset": "estat:une_rt_m", "code_filter": "EA20"}
                )
            ).structured_content
            assert d_est is not None and any(
                c["code"] == "EA20" for d in d_est["dimensions"] for c in d["codes"]
            )
            g_est = (
                await client.call_tool(
                    "cb_get_series",
                    {"series_ids": ["estat:UNE_RT_M:M.SA.TOTAL.PC_ACT.T.EA20"], "last_n": 2},
                )
            ).structured_content
            assert g_est is not None and g_est["series"][0]["observations"][-1]["value"] == 6.3

            # 19-20: NBB catalog search + DSD introspection + series fetch (Accept precedence fix)
            s_nbb = (
                await client.call_tool("cb_search_series", {"query": "Belgium", "provider": "nbb"})
            ).structured_content
            assert s_nbb is not None and s_nbb["count"] >= 1
            d_nbb = (
                await client.call_tool(
                    "cb_describe_dataset", {"dataset": "nbb:DF_EXR", "code_filter": "USD"}
                )
            ).structured_content
            assert d_nbb is not None and len(d_nbb["dimensions"]) == 2
            g_nbb = (
                await client.call_tool(
                    "cb_get_series", {"series_ids": ["nbb:DF_EXR:D.USD.EUR.SP00.A"], "last_n": 2}
                )
            ).structured_content
            assert g_nbb is not None and g_nbb["series"][0]["observations"][-1]["value"] == 1.0957

            # Queries 21-30: Analytical, pagination, batching, date ranges, formats, error recovery
            # 21-22: Historical & current policy_rate comparison
            c_hist = (
                await client.call_tool(
                    "cb_compare_indicators", {"indicator": "policy_rate", "as_of": "2025-06-30"}
                )
            ).structured_content
            assert c_hist is not None and all(e["as_of_value"] == 2.0 for e in c_hist["entries"])
            c_now = (
                await client.call_tool("cb_compare_indicators", {"indicator": "policy_rate"})
            ).structured_content
            assert c_now is not None and all(e["as_of_value"] == 2.5 for e in c_now["entries"])

            # 23: Historical date range start/end
            g_rng = (
                await client.call_tool(
                    "cb_get_series",
                    {
                        "series_ids": ["ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"],
                        "start": "2025-01-01",
                        "end": "2025-12-31",
                    },
                )
            ).structured_content
            assert g_rng is not None and len(g_rng["series"][0]["observations"]) == 1

            # 24: Detailed format with metadata
            g_det = (
                await client.call_tool(
                    "cb_get_series",
                    {
                        "series_ids": ["ecb:EXR:D.USD.EUR.SP00.A"],
                        "last_n": 1,
                        "response_format": "detailed",
                    },
                )
            ).structured_content
            assert g_det is not None and g_det["series"][0]["source_url"]

            # 25: Multi-provider batch fetch
            g_batch = (
                await client.call_tool(
                    "cb_get_series",
                    {
                        "series_ids": [
                            "ecb:EXR:D.USD.EUR.SP00.A",
                            "bis:WS_CBPOL:D.US",
                            "nbb:DF_EXR:D.USD.EUR.SP00.A",
                        ],
                        "last_n": 1,
                    },
                )
            ).structured_content
            assert g_batch is not None and len(g_batch["series"]) == 3

            # 26-27: Cursor pagination page 1 -> page 2
            p1 = (
                await client.call_tool("cb_describe_dataset", {"dataset": "ecb:EXR", "limit": 2})
            ).structured_content
            assert p1 is not None and p1.get("next_cursor") == "offset:2"
            p2 = (
                await client.call_tool(
                    "cb_describe_dataset", {"dataset": "ecb:EXR", "limit": 2, "cursor": "offset:2"}
                )
            ).structured_content
            assert p2 is not None and p2["dimensions"][1]["codes"] != p1["dimensions"][1]["codes"]

            # 28: Provider listing reflects all 4 synced catalogs
            lp = (await client.call_tool("cb_list_providers", {})).structured_content
            assert lp is not None and all(p["catalog_datasets"] >= 1 for p in lp["providers"])

            # 29: Wildcard key rejected with structured invalid_argument
            with pytest.raises(ToolError, match="invalid_argument"):
                await client.call_tool("cb_get_series", {"series_ids": ["ecb:EXR:D.*.EUR.SP00.A"]})

            # 30: Invalid cursor rejected with structured invalid_argument
            with pytest.raises(ToolError, match="invalid_argument"):
                await client.call_tool(
                    "cb_describe_dataset", {"dataset": "ecb:EXR", "cursor": "bad"}
                )

    asyncio.run(run_30())
