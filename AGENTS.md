# centralbank-data — agent guide

Public, library-first Python SDK, CLI, local SQLite FTS5 catalog/cache, and FastMCP 4 MCP server for European and UK central bank data warehouses.

## Key Documents
- [docs/DESIGN.md](docs/DESIGN.md) — architecture, exact-key `SeriesID`/`Observation` model, public API & error enum, SQLite WAL full-replace cache, SDMX dialect profiles, CLI/MCP contracts, prior-art record, and roadmap.
- [docs/CENTRAL_BANKS.md](docs/CENTRAL_BANKS.md) — live-verified technical reference for the supported warehouses (plus documented parked/blocked banks).
- [docs/PROVIDERS.md](docs/PROVIDERS.md) — provider capability matrix and documented limits.
- [docs/PERMISSIONS.md](docs/PERMISSIONS.md) — read-only public-data boundary and HTTP bearer contract.

## Rules
- **Public repository**: never commit private fleet names, internal hosts, credentials, or real personal records. All test fixtures must be synthetic or scrubbed public statistical payloads.
- **Zero-bloat core**: keep core models, transport, cache, and provider adapters free of MCP or DataFrame dependencies (`httpx` + `defusedxml` only; `[mcp]` is an optional extra; `SeriesData.to_pandas()` imports `pandas` lazily).
- **Single network boundary**: all HTTP requests must pass through `src/centralbank_data/transport.py` with TOML-pinned host allowlists, per-hop redirect validation, `16 MiB` decoded outbound streaming byte cap, pacing, and a minimal in-memory circuit breaker.
- **Offline CI**: no unit or contract test may contact a live central bank API. Enforce `ENFORCE_SKIP_LEDGER=1 make check` (`ruff`, `mypy --strict`, `pytest -m "not live"`, `surface.json` ratchet). Live staleness canaries are gated with `@pytest.mark.live`.
- **Data currency**: every curated series and indicator member needs a real `max_age_days`; `make live` must report it `current` before landing.
- **Search changes**: extend `EXAM` in `tests/test_search_quality.py` with the question that failed.
- **Provider changes**: adding or modifying a provider requires a TOML definition in `src/centralbank_data/provider_definitions/`, offline contract fixtures/tests, and an update to `docs/PROVIDERS.md`.
