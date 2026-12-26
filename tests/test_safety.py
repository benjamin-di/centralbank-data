"""Safety tests: static network boundary, allowlist, redirects, 16 MiB cap, breaker, 304."""

from __future__ import annotations

import ast
from pathlib import Path

import httpx
import pytest

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.providers.registry import PROVIDER_FACTORIES, load_provider_configs
from centralbank_data.transport import Transport

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "centralbank_data"
FORBIDDEN_NETWORK_MODULES = frozenset({"httpx", "requests", "urllib", "aiohttp"})


def test_only_transport_imports_network_libraries() -> None:
    """Static AST guard: no module outside transport.py may import HTTP libraries."""
    violations: list[str] = []
    for py_file in sorted(SRC_ROOT.rglob("*.py")):
        rel = py_file.relative_to(SRC_ROOT).as_posix()
        if rel == "transport.py":
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top in FORBIDDEN_NETWORK_MODULES:
                        violations.append(f"{rel}:{node.lineno} imports {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".", 1)[0]
                if top in FORBIDDEN_NETWORK_MODULES:
                    violations.append(f"{rel}:{node.lineno} from {node.module}")
    assert violations == [], f"Network imports outside transport.py: {violations}"


def test_toml_and_registry_parity() -> None:
    configs = load_provider_configs()
    assert set(configs.keys()) == set(PROVIDER_FACTORIES.keys())
    assert "ecb" in configs
    assert "data-api.ecb.europa.eu" in configs["ecb"].allowed_hosts


def test_transport_rejects_disallowed_host_and_http_scheme() -> None:
    transport = Transport(
        min_interval_seconds=0,
        client=httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200))),
    )
    allowed = frozenset({"data-api.ecb.europa.eu"})

    with pytest.raises(CentralBankError) as exc_info:
        transport.get("https://evil.example.com/data", provider="ecb", allowed_hosts=allowed)
    assert exc_info.value.code == ErrorCode.INVALID_ARGUMENT

    with pytest.raises(CentralBankError) as exc_info2:
        transport.get(
            "http://data-api.ecb.europa.eu/service", provider="ecb", allowed_hosts=allowed
        )
    assert exc_info2.value.code == ErrorCode.INVALID_ARGUMENT


def test_transport_refuses_off_allowlist_redirect() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://attacker.example/steal"})

    transport = Transport(
        min_interval_seconds=0,
        client=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False),
    )
    with pytest.raises(CentralBankError) as exc_info:
        transport.get(
            "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
            provider="ecb",
            allowed_hosts=frozenset({"data-api.ecb.europa.eu"}),
        )
    assert exc_info.value.code == ErrorCode.PROVIDER_UNAVAILABLE


def test_transport_enforces_decoded_streaming_byte_cap() -> None:
    big_body = b"x" * 2048

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=big_body)

    transport = Transport(
        min_interval_seconds=0,
        max_response_bytes=1024,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(CentralBankError) as exc_info:
        transport.get(
            "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
            provider="ecb",
            allowed_hosts=frozenset({"data-api.ecb.europa.eu"}),
        )
    assert exc_info.value.code == ErrorCode.RESPONSE_TOO_LARGE


def test_transport_in_memory_circuit_breaker_and_cooldown() -> None:
    now = [100.0]

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "30"})

    transport = Transport(
        min_interval_seconds=0,
        clock=lambda: now[0],
        sleeper=lambda _: None,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    allowed = frozenset({"data-api.ecb.europa.eu"})
    with pytest.raises(CentralBankError) as exc1:
        transport.get(
            "https://data-api.ecb.europa.eu/service/x", provider="ecb", allowed_hosts=allowed
        )
    assert exc1.value.code == ErrorCode.RATE_LIMITED
    assert exc1.value.retry_after_seconds == 30

    is_open, ra = transport.breaker_status("ecb")
    assert is_open is True
    assert ra == 30

    # Advancing clock past cooldown closes the breaker
    now[0] = 135.0
    is_open2, ra2 = transport.breaker_status("ecb")
    assert is_open2 is False
    assert ra2 is None


def test_transport_passes_if_modified_since_and_returns_304() -> None:
    seen_headers: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(req.headers))
        return httpx.Response(304, headers={"Last-Modified": "Fri, 27 Nov 2026 15:00:00 GMT"})

    transport = Transport(
        min_interval_seconds=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    resp = transport.get(
        "https://data-api.ecb.europa.eu/service/data/EXR/D.USD.EUR.SP00.A",
        provider="ecb",
        allowed_hosts=frozenset({"data-api.ecb.europa.eu"}),
        headers={"If-Modified-Since": "Fri, 27 Nov 2026 15:00:00 GMT"},
    )
    assert resp.status_code == 304
    assert seen_headers.get("if-modified-since") == "Fri, 27 Nov 2026 15:00:00 GMT"


def test_transport_stream_to_file_allowlist_redirect_cap_and_sha256(tmp_path: Path) -> None:
    """Verify Transport.stream_to_file enforces allowlist, redirects, byte cap + unlink, and SHA-256."""
    import hashlib

    payload = b"LEI_Code,Amount\n213800DBQIB6VBNU5C64,42.5\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/redirect-bad":
            return httpx.Response(302, headers={"Location": "https://attacker.example/steal"})
        if req.url.path == "/big":
            return httpx.Response(200, content=b"x" * 2048)
        return httpx.Response(200, content=payload)

    transport = Transport(
        min_interval_seconds=0,
        max_response_bytes=1024,
        client=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False),
    )
    allowed = frozenset({"www.eba.europa.eu"})
    dest = tmp_path / ".downloads" / "sample.csv.part"

    # 1. Disallowed host and non-HTTPS rejected
    with pytest.raises(CentralBankError) as err_host:
        transport.stream_to_file(
            "https://evil.example.com/file.csv", dest, provider="supervisory", allowed_hosts=allowed
        )
    assert err_host.value.code == ErrorCode.INVALID_ARGUMENT
    assert not dest.exists()

    with pytest.raises(CentralBankError) as err_scheme:
        transport.stream_to_file(
            "http://www.eba.europa.eu/file.csv", dest, provider="supervisory", allowed_hosts=allowed
        )
    assert err_scheme.value.code == ErrorCode.INVALID_ARGUMENT
    assert not dest.exists()

    # 2. Off-allowlist redirect refused
    with pytest.raises(CentralBankError) as err_redir:
        transport.stream_to_file(
            "https://www.eba.europa.eu/redirect-bad",
            dest,
            provider="supervisory",
            allowed_hosts=allowed,
        )
    assert err_redir.value.code == ErrorCode.PROVIDER_UNAVAILABLE
    assert not dest.exists()

    # 3. Byte cap enforced and partial file unlinked
    with pytest.raises(CentralBankError) as err_cap:
        transport.stream_to_file(
            "https://www.eba.europa.eu/big",
            dest,
            provider="supervisory",
            allowed_hosts=allowed,
            max_bytes=512,
        )
    assert err_cap.value.code == ErrorCode.RESPONSE_TOO_LARGE
    assert not dest.exists()

    # 4. Valid stream writes file and returns exact SHA-256 & byte count
    res = transport.stream_to_file(
        "https://www.eba.europa.eu/ok.csv",
        dest,
        provider="supervisory",
        allowed_hosts=allowed,
        max_bytes=1024,
    )
    assert res.status_code == 200
    assert res.bytes_written == len(payload)
    assert res.sha256 == expected_sha
    assert dest.read_bytes() == payload
