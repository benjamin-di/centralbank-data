# Changelog

All notable changes to `centralbank-data` will be documented in this file.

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
