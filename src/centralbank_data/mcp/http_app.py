"""Streamable HTTP ASGI wrapper: bearer auth, Host/Origin guard, 1 MiB cap, and /health."""

from __future__ import annotations

import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from fastmcp import FastMCP

from centralbank_data.telemetry import reset_caller_hash, set_caller_hash

MAX_HTTP_BODY_BYTES = 1 * 1024 * 1024  # 1 MiB
MIN_BEARER_LEN = 32


def parse_bearer_tokens(raw: str | None) -> list[str]:
    """Parse comma-separated backend bearer tokens, requiring >=32 chars each."""
    if not raw:
        return []
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    for tok in tokens:
        if len(tok) < MIN_BEARER_LEN:
            raise ValueError(f"Each HTTP bearer token must be at least {MIN_BEARER_LEN} chars.")
    return tokens


def build_http_app(
    mcp: FastMCP,
    *,
    bearer_tokens: list[str],
    allowed_hosts: list[str],
    caller_header: str = "x-caller-id",
) -> Any:
    """Wrap FastMCP's Streamable HTTP ASGI app with bearer auth, Host/Origin guard, 1 MiB cap, and /health."""
    if not bearer_tokens:
        raise ValueError(
            "Refusing to start HTTP MCP server without a configured bearer token (>=32 chars)."
        )
    allowed_host_set = {h.lower() for h in allowed_hosts}
    inner_app = mcp.http_app(path="/mcp", stateless_http=True, json_response=True)

    async def asgi_app(
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await inner_app(scope, receive, send)
            return

        path = scope.get("path", "")
        raw_headers: list[tuple[bytes, bytes]] = scope.get("headers", [])

        async def send_json(status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": status,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})

        # Anonymous liveness health check
        if path == "/health" and scope.get("method", "").upper() == "GET":
            await send_json(200, {"status": "ok"})
            return

        # Check duplicate Host headers and validate Host / Origin
        host_vals = [v.decode("latin-1").lower() for k, v in raw_headers if k.lower() == b"host"]
        if len(host_vals) != 1:
            await send_json(400, {"error": "invalid_host_header"})
            return
        host_only = host_vals[0].split(":", 1)[0]
        if host_vals[0] not in allowed_host_set and host_only not in allowed_host_set:
            await send_json(403, {"error": "host_not_allowed"})
            return

        origin_vals = [
            v.decode("latin-1").lower() for k, v in raw_headers if k.lower() == b"origin"
        ]
        for orig in origin_vals:
            orig_host = orig.split("://", 1)[-1].split("/", 1)[0]
            orig_host_only = orig_host.split(":", 1)[0]
            if orig_host not in allowed_host_set and orig_host_only not in allowed_host_set:
                await send_json(403, {"error": "origin_not_allowed"})
                return

        # Mandatory constant-time bearer check
        auth_vals = [v.decode("latin-1") for k, v in raw_headers if k.lower() == b"authorization"]
        if len(auth_vals) != 1 or not auth_vals[0].startswith("Bearer "):
            await send_json(401, {"error": "unauthorized"})
            return
        provided = auth_vals[0][7:].strip()
        if not any(hmac.compare_digest(provided, tok) for tok in bearer_tokens):
            await send_json(401, {"error": "unauthorized"})
            return

        # Optional caller header hashed only for observability
        caller_hash: str | None = None
        caller_hdr_bytes = caller_header.lower().encode("ascii")
        for k, v in raw_headers:
            if k.lower() == caller_hdr_bytes and v:
                caller_hash = hashlib.sha256(v).hexdigest()[:12]
                break

        # Enforce 1 MiB inbound body cap
        cl_vals = [v.decode("latin-1") for k, v in raw_headers if k.lower() == b"content-length"]
        if cl_vals and cl_vals[0].isdigit() and int(cl_vals[0]) > MAX_HTTP_BODY_BYTES:
            await send_json(413, {"error": "payload_too_large"})
            return

        buffered = bytearray()
        more = True
        while more:
            msg = await receive()
            chunk = msg.get("body", b"")
            buffered.extend(chunk)
            if len(buffered) > MAX_HTTP_BODY_BYTES:
                await send_json(413, {"error": "payload_too_large"})
                return
            more = bool(msg.get("more_body", False))

        sent_body = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": bytes(buffered), "more_body": False}
            return {"type": "http.request", "body": b"", "more_body": False}

        c_tok = set_caller_hash(caller_hash)
        try:
            await inner_app(scope, replay_receive, send)
        finally:
            reset_caller_hash(c_tok)

    return asgi_app
