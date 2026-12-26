"""MCP wire tests: golden tools/list budget, zero root combinators, docs parity, stdio & HTTP."""

from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client

from centralbank_data.indicators import CANONICAL_INDICATORS
from centralbank_data.mcp.server import build_http_app, create_mcp_server, parse_bearer_tokens
from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.service import CentralBankService
from tests.conftest import fixture_clock, make_ecb_fake_transport

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS = [
    "cb_compare_indicators",
    "cb_describe_dataset",
    "cb_get_bank_facts",
    "cb_get_series",
    "cb_list_bank_metrics",
    "cb_list_providers",
    "cb_search_banks",
    "cb_search_series",
    "cb_status",
]
FORBIDDEN_ROOT_COMBINATORS = frozenset({"oneOf", "anyOf", "allOf", "not", "if"})


def test_mcp_tool_surface_budget_annotations_and_docs_parity(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    mcp = create_mcp_server(service=svc)

    async def inspect_tools() -> list[Any]:
        async with Client(mcp) as client:
            return list(await client.list_tools())

    tools = asyncio.run(inspect_tools())
    names = sorted(t.name for t in tools)
    assert names == EXPECTED_TOOLS

    serialized = json.dumps([t.model_dump(mode="json") for t in tools])
    assert len(serialized.encode("utf-8")) < 12 * 1024, (
        f"tools/list exceeded 12 KiB budget: {len(serialized)} bytes"
    )

    for tool in tools:
        schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
        assert not (set(schema.keys()) & FORBIDDEN_ROOT_COMBINATORS), (
            f"Tool {tool.name} has forbidden root combinator in inputSchema"
        )
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True

    # Docs match surface: every tool name appears in docs/DESIGN.md
    design_text = (REPO_ROOT / "docs" / "DESIGN.md").read_text(encoding="utf-8")
    for name in EXPECTED_TOOLS:
        assert name in design_text, f"Tool {name} missing from docs/DESIGN.md"


def test_readme_counts_match_the_code() -> None:
    """Regression: the README described v0.3.0 and 10 providers for five releases."""
    configs = load_provider_configs()
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert f"**{len(configs)} providers:**" in readme
    for cfg in configs.values():
        assert cfg.name in readme, cfg.name
    assert f"**{len(CANONICAL_INDICATORS)} cross-country indicators:**" in readme
    for key in CANONICAL_INDICATORS:
        assert f"`{key}`" in readme, key
    assert f"{len(EXPECTED_TOOLS)} read-only tools" in readme
    for tool in EXPECTED_TOOLS:
        assert f"`{tool}`" in readme, tool
    assert sum(len(c.seed_series) for c in configs.values()) >= 3_000
    matrix = (REPO_ROOT / "docs" / "PROVIDERS.md").read_text(encoding="utf-8")
    for key in configs:
        assert f"| `{key}` |" in matrix, key


def test_changelog_covers_the_current_version() -> None:
    version = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    changelog = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"[{version}]" in changelog


@pytest.mark.surface("mcp:cb_list_providers")
@pytest.mark.surface("mcp:cb_search_series")
@pytest.mark.surface("mcp:cb_describe_dataset")
@pytest.mark.surface("mcp:cb_get_series")
@pytest.mark.surface("mcp:cb_status")
def test_mcp_all_five_tools_wire_roundtrip_and_per_id_errors(tmp_path: Path) -> None:
    svc = CentralBankService(
        cache_dir=tmp_path,
        enabled_providers=["ecb"],
        transport=make_ecb_fake_transport(),
        clock=fixture_clock,
    )
    mcp = create_mcp_server(service=svc)

    async def run_calls() -> None:
        async with Client(mcp) as client:
            r1 = await client.call_tool("cb_list_providers", {})
            assert not r1.is_error
            assert r1.structured_content["providers"][0]["provider"] == "ecb"

            r2 = await client.call_tool("cb_search_series", {"query": "EUR/USD"})
            assert not r2.is_error
            assert r2.structured_content["hits"][0]["kind"] == "series"

            r3 = await client.call_tool("cb_describe_dataset", {"dataset": "ecb:EXR", "limit": 2})
            assert not r3.is_error
            assert r3.structured_content["next_cursor"] == "offset:2"

            # Mixed valid + invalid ID: overall ok, per-ID error recorded
            r4 = await client.call_tool(
                "cb_get_series",
                {
                    "series_ids": ["ecb:EXR:D.USD.EUR.SP00.A", "ecb:EXR:D.ZZZ.EUR.SP00.A"],
                    "response_format": "detailed",
                },
            )
            assert not r4.is_error
            s_items = r4.structured_content["series"]
            assert s_items[0]["ok"] is True and s_items[0]["unit"] == "USD"
            assert s_items[1]["ok"] is False and s_items[1]["error"]["code"] == "not_found"

            # All IDs failing -> isError=True and NO structuredContent
            r_err = await client.call_tool(
                "cb_get_series",
                {"series_ids": ["ecb:EXR:D.ZZZ.EUR.SP00.A"]},
                raise_on_error=False,
            )
            assert r_err.is_error is True
            assert r_err.structured_content is None
            env = json.loads(r_err.content[0].text)
            assert env["error"]["code"] == "not_found"

            r5 = await client.call_tool("cb_status", {"check": True})
            assert not r5.is_error
            assert r5.structured_content["providers"][0]["canary_ok"] is True

    asyncio.run(run_calls())


def test_mcp_http_security_boundary_bearer_host_origin_and_body_cap(tmp_path: Path) -> None:
    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    mcp = create_mcp_server(service=svc)

    with pytest.raises(ValueError, match="without a configured bearer"):
        build_http_app(mcp, bearer_tokens=[], allowed_hosts=["127.0.0.1"])

    with pytest.raises(ValueError, match="at least 32"):
        parse_bearer_tokens("short-token")

    tok1 = "a" * 32
    tok2 = "b" * 40
    tokens = parse_bearer_tokens(f"{tok1},{tok2}")
    app = build_http_app(mcp, bearer_tokens=tokens, allowed_hosts=["127.0.0.1", "localhost"])

    async def check_http() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            # 1. Anonymous /health -> 200
            r_h = await client.get("/health")
            assert r_h.status_code == 200

            # 2. Missing bearer -> 401
            r_unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
            assert r_unauth.status_code == 401

            # 3. Disallowed Host -> 403
            r_host = await client.post(
                "/mcp",
                headers={"Host": "evil.example", "Authorization": f"Bearer {tok1}"},
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            )
            assert r_host.status_code == 403

            # 4. Disallowed Origin -> 403
            r_orig = await client.post(
                "/mcp",
                headers={
                    "Host": "127.0.0.1",
                    "Origin": "https://evil.example",
                    "Authorization": f"Bearer {tok1}",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            )
            assert r_orig.status_code == 403

            # 5. Oversized >1 MiB body -> 413
            r_big = await client.post(
                "/mcp",
                headers={"Host": "127.0.0.1", "Authorization": f"Bearer {tok2}"},
                content=b"x" * (1024 * 1024 + 10),
            )
            assert r_big.status_code == 413

    asyncio.run(check_http())


def test_mcp_tool_literals_match_canonical_registries(tmp_path: Path) -> None:
    """MCP tool Literal schemas stay in sync with CANONICAL_INDICATORS and BreakdownPreset."""
    from typing import get_args

    from centralbank_data.indicators import CANONICAL_INDICATORS
    from centralbank_data.supervisory.models import BreakdownPreset

    svc = CentralBankService(cache_dir=tmp_path, transport=make_ecb_fake_transport())
    mcp = create_mcp_server(service=svc)

    async def inspect_schemas() -> None:
        async with Client(mcp) as client:
            tools = {t.name: t for t in await client.list_tools()}

            cmp_schema = tools["cb_compare_indicators"].input_schema
            ind_prop = cmp_schema["properties"]["indicator"]
            assert set(ind_prop["enum"]) == set(CANONICAL_INDICATORS)

            facts_schema = tools["cb_get_bank_facts"].input_schema
            bd_prop = facts_schema["properties"]["breakdown"]
            bd_enums: set[str] = set()
            if "enum" in bd_prop:
                bd_enums.update(bd_prop["enum"])
            for variant in bd_prop.get("anyOf", []):
                if "enum" in variant:
                    bd_enums.update(variant["enum"])
            assert bd_enums == set(get_args(BreakdownPreset))

    asyncio.run(inspect_schemas())
