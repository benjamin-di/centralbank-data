# centralbank-data — agent guide

Public, library-first Python SDK, CLI, local SQLite FTS5 catalog/cache, and FastMCP 4 MCP server for European and UK central bank data warehouses.

## Key Documents
- [docs/DESIGN.md](docs/DESIGN.md) — architecture, unified `SeriesID`/`Observation` model, caching, MCP surface contract, prior-art record, and roadmap.
- [docs/CENTRAL_BANKS.md](docs/CENTRAL_BANKS.md) — technical reference for all 20 targeted central bank / statistical warehouses.
- [docs/PROVIDERS.md](docs/PROVIDERS.md) — provider capability matrix and documented limits.

## Rules
- **Public repository**: never commit private fleet names, internal hosts, credentials, or real personal records. All test fixtures must be synthetic or scrubbed public statistical payloads.
- **Library-first**: keep core models, transport, cache, and provider adapters free of MCP, pandas, or polars dependencies (`[mcp]`, `[pandas]`, `[polars]` are optional extras).
- **Single network boundary**: all HTTP requests must pass through `src/centralbank_data/transport.py` with TOML-pinned host allowlists, pacing, and circuit-breaker guards.
- **Offline CI**: no unit or contract test may contact a live central bank API. Live smoke tests must be gated with `@pytest.mark.live`.
- **Provider changes**: adding or modifying a provider requires a TOML definition in `src/centralbank_data/provider_definitions/`, offline contract fixtures/tests, and an update to `docs/PROVIDERS.md`.
