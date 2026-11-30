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
            assert len(providers) == 10
            assert {"ecb", "boe", "snb", "riksbank", "nationalbanken"}.issubset(providers)

            r_search = await client.call_tool("cb_search_series", {"query": "SARON"})
            assert not r_search.is_error
            assert any(
                h["id"] == "snb:snbgwdzid:D0=SARON" for h in r_search.structured_content["hits"]
            )

            r_status = await client.call_tool("cb_status", {"check": False})
            assert not r_status.is_error
            assert len(r_status.structured_content["providers"]) == 10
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
    assert len(prov_payload) == 10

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
    assert p4.stderr == ""
    lines = [line.strip() for line in p4.stdout.splitlines() if line.strip()]
    assert lines[0] == "series_id,period,date,value,status"
    assert len(lines) >= 2
