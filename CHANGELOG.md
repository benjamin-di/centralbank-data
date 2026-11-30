# Changelog

All notable changes to `centralbank-data` will be documented in this file.

## [0.1.0] - 2026-11-30

### Added
- **Zero-bloat Python SDK (`>=3.11`)**: `CentralBankService`, frozen `SeriesID`/`Observation`/`SeriesData` (with lazy `to_pandas()`), closed `ErrorCode`/`CentralBankError`, requiring only `httpx` and `defusedxml`.
- **Single network boundary (`transport.py`)**: TOML host allowlist, per-hop redirect validation, `16 MiB` decoded streaming byte cap (`response_too_large`), in-process pacing, minimal in-memory circuit breaker, and `If-Modified-Since` `304` revalidation.
- **SQLite WAL cache & sanitized FTS5 catalog (`cache.py`)**: Full-series atomic replace, `PRAGMA user_version` rebuild, stale-on-provider-failure fallback (`stale=True`), and special-character-safe FTS5 search.
- **SDMX 2.1 dialect engine & ECB provider**: XML dataflow/DSD/codelist parser, full `format=csvdata` parser (`OBS_STATUS`, `UNIT`/`UNIT_MEASURE`, `UNIT_MULT`, `TITLE`), exact `get_series()` + uncached `select()`, and 28 live-verified curated ECB seed series (`FM`, `EST`, `EXR`, `YC`, `HICP`, `BSI`, `MIR`).
- **`cbdata` CLI**: `providers`, `search`, `describe`, `fetch` (`json`/`csv`/`table`), `sync-catalog` with POSIX exit codes (`0`/`2`/`1`) and clean stdout/stderr separation.
- **5-tool read-only FastMCP 4 MCP server (`[mcp]` extra)**: `cb_list_providers`, `cb_search_series`, `cb_describe_dataset`, `cb_get_series`, `cb_status` over stdio and bearer-protected Streamable HTTP (`1 MiB` body cap, Host/Origin guard, `/health`).
- **Deterministic verification**: `ENFORCE_SKIP_LEDGER=1 make check`, schema-1 `surface.json` ratchet, Hypothesis stateful cache & FTS5 property tests, 10-task fixture eval suite, and gated live ECB staleness canary.
