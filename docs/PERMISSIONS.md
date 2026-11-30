# Permissions & Multi-User Model

`centralbank-data` serves **public, read-only central bank statistical data**. There are no user accounts, no provider logins, no personal data, and no write/mutation tools (every MCP tool is class **R0 read-only**).

## Recorded Deviation from Account-Bearing Multi-User Servers

Because every upstream dataset is public and anonymous (optional operator API keys such as `RIKSBANK_API_KEY` are operator-level rate-limit keys, never per-person accounts):

- **No per-person accounts or state directories**: the local SQLite metadata catalog and observation cache are shared across callers.
- **Stateless cursors**: pagination cursors in `cb_describe_dataset` are stateless offset/filter tokens with no server-side per-person cursor store.
- **No standalone hashed-token user registry** in `v0.1.0`: remote HTTP deployments sit behind an authenticating gateway or reverse proxy.
- **In-memory circuit breaker (no persisted breaker / daily quota)**: because all upstream calls are keyless, read-only public statistical queries paced in-process, `v0.1.0` uses a minimal in-memory circuit breaker rather than a persisted quota store.

## HTTP Server Security Boundary

When running the optional Streamable HTTP MCP server (`centralbank-data-mcp --transport http`):

| Endpoint / Surface | Authentication | Notes |
|---|---|---|
| `GET /health` | Anonymous (liveness only) | Never contacts upstream central bank APIs. |
| `POST /mcp` (all tools including `cb_status`) | Mandatory backend bearer (`>= 32` chars, constant-time compare, comma-separated rotation) | Server refuses to start over HTTP without a configured backend bearer. |

- **Host & Origin validation**: `host_origin_protection=True` with explicit allowed hosts; duplicate authority headers are refused.
- **Request body cap**: `1 MiB` maximum inbound HTTP request body.
- **Loopback bind**: defaults to `127.0.0.1` outside containers.
- **Gateway caller header**: if an authenticating gateway forwards a caller-identity header alongside the backend bearer, it is hashed for stderr JSONL observability only (never logged in plaintext, never used to partition public statistical caches). `cb_status` is callable with the backend bearer alone for monitoring workloads.

## Trust Boundaries

- **Upstream provider content is untrusted data**: dataset titles, dimension labels, and footnotes are stripped of control/ANSI characters before returning to MCP clients.
- **No arbitrary URLs**: `transport.py` enforces a static per-provider host allowlist from `provider_definitions/*.toml` on every request and every redirect hop.
- **No secret leakage**: optional operator API keys are read from environment variables only, never logged, never returned in tool results, and never written to SQLite.
