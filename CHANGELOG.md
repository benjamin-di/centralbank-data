# Changelog

All notable changes to `centralbank-data` will be documented in this file.

## [0.3.1] - 2026-11-30

### Added
- Non-root, read-only-rootfs compatible `Dockerfile` (`centralbank-data-mcp --transport http --host 0.0.0.0 --port 8080 --cache-dir /state`) and `.github/workflows/docker.yml` publishing `ghcr.io/benjamin-di/centralbank-data` on tagged releases.
- Real-wire Streamable HTTP TCP, stdio subprocess, and CLI subprocess E2E suite (`tests/test_e2e.py`).

## [0.3.0] - 2026-11-30

### Added
- **Swiss National Bank (`snb`)**: Cube REST/CSV adapter with `?dimSel=` single-series filtering, UTF-8 BOM + 2-line preamble stripping, `snbgwdzid` (`LZ` policy rate + `SARON`), `plkopr` (`VVP` Swiss CPI YoY), and explicit per-100 FX normalization (`DKK100`, `NOK100`).
- **Sveriges Riksbank (`riksbank`)**: Dual-API REST JSON adapter covering `/swea/v1/` (`SECBREPOEFF`, `SEGVB10YC`) and `/swestr/v1/all/SWESTR`, with optional `RIKSBANK_API_KEY` (`Ocp-Apim-Subscription-Key`).
- **Danmarks Nationalbank (`nationalbanken`)**: StatBank v1 REST adapter (`DN*` table discovery on `api.statbank.dk/v1/`, explicit `POST /v1/data` variable selection with `Tid=["(-n+500)"]` daily windowing, `YYYYMmmDdd` date normalization).
- Extended `compare_indicators` across all 10 roadmap providers (7 central banks in `policy_rate`, 5 in `overnight_rate`, 5 in `gov_yield_10y`, 3 in `cpi_yoy`).

## [0.2.0] - 2026-11-30

### Added
- **Bank of England (`boe`) IADB CSV provider**: `CSVF=TT` title extraction, `302 -> ErrorPage.asp` error interception, blank trailing cell handling, catalog-frequency date normalization (`LPMAUYN` monthly vs daily rates/FX), and 6 curated seed series (`IUDBEDR`, `IUDSOIA`, `IUDMNPY`, `XUDLUSS`, `XUDLERS`, `LPMAUYN`).
- **5 SDMX-native European profiles**:
  - **BIS (`bis`)** — SDMX v2 JSON dataflows + `CL_BIS_UNIT` numeric unit mapping (`368` → `"Per cent per year"`), `WS_CBPOL`.
  - **Deutsche Bundesbank (`bbk`)** — `/rest/metadata/dataflow/BBK`, `format=sdmx_csv`, pinned `Accept-Language: en`, `"."` missing weekend token, `BBEX3` & `BBSIS` 10Y Bund.
  - **Norges Bank (`nb`)** — `;` interleaved CSV, `IR` policy rate, `SHORT_RATES` NOWA, `GOVT_GENERIC_RATES` 10Y bond, `EXR`.
  - **Eurostat (`estat`)** — `lazy_catalog = true` guard (7.08 MiB catalog), `prc_hicp_minr/M.RCH_A.TOTAL.EA`.
  - **National Bank of Belgium (`nbb`)** — `nsidisseminate-stat.nbb.be/rest`, agency `BE2`, `DF_EXR`.
- **Cross-bank `compare_indicators`**: Python SDK (`CentralBankService.compare_indicators`), CLI (`cbdata compare`), and 6th read-only MCP tool (`cb_compare_indicators`) with step/forward-fill alignment and per-provider partial-failure resilience.

## [0.1.0] - 2026-11-30

### Added
- Zero-bloat Python SDK (`>=3.11`, `httpx` + `defusedxml`), `transport.py`, SQLite WAL full-replace cache + sanitized FTS5, SDMX 2.1 engine + ECB provider (28 seed series), `cbdata` CLI, and 5-tool FastMCP 4 MCP server.
