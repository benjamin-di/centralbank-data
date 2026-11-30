# centralbank-data

Unified **Python SDK**, **CLI**, **local metadata catalog & cache**, and **MCP server** for European and UK central bank data warehouses — starting with the **European Central Bank (ECB)**.

`centralbank-data` is built **library-first** with a **2-dependency pure-Python core** (`httpx[http2]` + `defusedxml`): downstream Python applications, risk/analytics pipelines, and notebooks can import the core package directly with zero MCP, pandas, pyarrow, or lxml overhead, while AI agents query the exact same normalized service through a compact, read-only MCP surface.

> **Status:** Architecture & warehouse reference verified against live endpoints (pre-`0.1.0`). Implementation begins with Phase 1 (core engine, zero-bloat SDMX 2.1/3.0 engine, and full ECB Data Portal support).

## Why this exists

European and UK central banks publish rich, free, authoritative macroeconomic and financial datasets — policy rates, yield curves, exchange rates, HICP inflation, money supply, bank lending surveys, credit aggregates, and balance sheets — but their data warehouses are fragmented across:

- **SDMX 2.1 / 3.0 REST APIs** (ECB, Deutsche Bundesbank, Norges Bank, BIS, Eurostat)
- **Custom REST / Cube APIs** (Swiss National Bank, Sveriges Riksbank, Banco de Portugal, NBP, CNB, Banca d'Italia FX)
- **Opendatasoft & StatBank/PxWeb portals** (Banque de France, Danmarks Nationalbank)
- **Legacy CSV / XML / SOAP endpoints** (Bank of England IADB, OeNB, MNB)

Working directly against these warehouses has two recurring friction points:
1. **Cryptic series keys & heavy metadata**: querying ECB requires knowing keys like `FM.B.U2.EUR.4F.KR.DFR.LEV` across 215 SDMX dataflows; Bank of England IADB has no search API at all; Eurostat's dataflow catalog alone is 7.1 MB (8,167 datasets).
2. **Inconsistent wire formats & revision semantics**: CSV delimiters (`,` vs `;`), UTF-8 BOMs, UTF-16LE without BOM (Bank of Finland), non-ISO dates (`02 Jan 2026`), missing-value markers, and historical revisions vary by bank.

`centralbank-data` solves both once:
- **Normalized data model**: one `SeriesID` (`<provider>:<dataset>:<key>`), one `Observation` schema with revision-aware upsert caching, and canonical cross-bank indicator aliases (`policy_rate`, `overnight_rate`, `fx_spot`, `gov_yield_10y`, `cpi_yoy`).
- **Local SQLite FTS5 catalog & observation cache**: plain-English search across dataflows, codelists, and curated series without dumping megabytes of SDMX XML into LLM context or hammering central bank servers.
- **Multiple thin interfaces over one synchronous core**:
  - **Python SDK** (`pip install centralbank-data`) — 2 pure-Python deps (`httpx[http2]`, `defusedxml`), zero MCP/pandas/pyarrow/lxml bloat.
  - **CLI** (`cbdata`) — ad-hoc inspection, catalog sync, CSV/Parquet export.
  - **MCP server** (`pip install "centralbank-data[mcp]"`) — compact, read-only FastMCP 4 server over stdio or Streamable HTTP.
  - **DataFrame / Parquet extras** (`[pandas]`, `[polars]`, `[parquet]`) — optional conversions for analytics pipelines.

## Planned Coverage

| Phase | Central Banks / Hubs | Protocol Family |
|---|---|---|
| **Phase 1 (MVP)** | **ECB** (215 dataflows on `data-api.ecb.europa.eu`) | Zero-dep SDMX 2.1/3.0 engine |
| **Phase 2** | **Bank of England (BoE IADB)** + **Bundesbank**, **Norges Bank**, **BIS**, **Eurostat** | BoE IADB CSV adapter + shared SDMX engine |
| **Phase 3A** | **SNB**, **Sveriges Riksbank** (SWEA + SWESTR), **Banque de France**, **Banco de Portugal**, **Danmarks Nationalbank** | Clean modern REST / Cube / ODS / StatBank adapters |
| **Phase 3B (Narrow / Specialized)** | **NBP** (FX/gold), **CNB** (FX/PRIBOR), **Banca d'Italia** (FX), **Bank of Finland** (FX), **OeNB** (ISAweb), **MNB** (SOAP FX) | Narrow FX/rate adapters (macro covered via BIS/ECB) |
| **Deferred / WAF-Gated** | **NBB** (TCP reset), **DNB** (Akamai 403 + APIM key), **Banco de España** (undocumented series catalog) | Tracked in [docs/CENTRAL_BANKS.md](docs/CENTRAL_BANKS.md) |

## Documentation

- [Architecture & Design](docs/DESIGN.md) — system layers, data model, caching & revision semantics, MCP surface contract, prior-art & prototype evidence, and roadmap.
- [Central Bank Data Warehouses](docs/CENTRAL_BANKS.md) — live-verified technical reference of all 20 institutions (exact endpoints, payload sizes, auth, discovery, verified series keys, quirks, and blockers).
- [Provider Capability Matrix](docs/PROVIDERS.md) — per-provider scope, status, supported capabilities, and documented limits.
- [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

## License

Apache-2.0 — see [LICENSE](LICENSE).
