# centralbank-data

Unified **Python SDK**, **CLI**, **local metadata catalog & cache**, and **MCP server** for European and UK central bank data warehouses — starting with the **European Central Bank (ECB)**.

`centralbank-data` is built **library-first**: downstream Python applications, risk/analytics pipelines, and notebooks can import the core package directly with zero MCP dependency, while AI agents can query the exact same normalized service through a compact, read-only MCP surface.

> **Status:** Early architecture & documentation phase (pre-`0.1.0`). Implementation begins with Phase 1 (core engine, shared SDMX 2.1/3.0 adapter via [`pysdmx`](https://github.com/bis-med-it/pysdmx), and full ECB Data Portal support).

## Why this exists

European and UK central banks publish rich, free, authoritative macroeconomic and financial datasets — policy rates, yield curves, exchange rates, HICP inflation, money supply, bank lending surveys, credit aggregates, and balance sheets — but their data warehouses are fragmented across:

- **SDMX 2.1 / 3.0 REST APIs** (ECB, Deutsche Bundesbank, Norges Bank, NBB, BIS, Eurostat)
- **Custom REST / Cube APIs** (Swiss National Bank, Sveriges Riksbank, Banco de Portugal, Banco de España, NBP, CNB)
- **Opendatasoft & PxWeb portals** (Banque de France, Danmarks Nationalbank, Bank of Finland)
- **Legacy CSV / XML / SOAP endpoints** (Bank of England IADB, OeNB, MNB)

Working directly against these warehouses has two recurring friction points:
1. **Cryptic series keys & heavy metadata**: querying ECB requires knowing keys like `FM.B.U2.EUR.4F.KR.DFR.LEV` across nested SDMX dataflows and codelists; Bank of England IADB has no search API at all.
2. **Repeated fetching & inconsistent schemas**: date formats (`2026-Q1`, `02 Jan 2026`, `2026-01`), missing-value flags, units, and CSV delimiters vary by bank.

`centralbank-data` solves both once:
- **Normalized data model**: one `SeriesID` (`<provider>:<dataset>:<key>`), one `Observation` schema, and canonical cross-bank indicator aliases (e.g., `policy_rate`, `overnight_rate`, `fx_spot`, `gov_yield_10y`).
- **Local SQLite FTS5 catalog & observation cache**: plain-English search across dataflows, codelists, and curated series without dumping megabytes of SDMX XML into LLM context or hammering central bank servers.
- **Multiple thin interfaces over one synchronous core**:
  - **Python SDK** (`pip install centralbank-data`) — zero MCP or pandas requirement in the core package.
  - **CLI** (`cbdata`) — ad-hoc inspection, catalog sync, CSV/Parquet export.
  - **MCP server** (`pip install "centralbank-data[mcp]"`) — compact, read-only FastMCP 4 server over stdio or Streamable HTTP.
  - **DataFrame adapters** (`[pandas]`, `[polars]`) — optional conversions for analytics pipelines.

## Planned Coverage

| Phase | Central Banks / Hubs | Protocol Family |
|---|---|---|
| **Phase 1 (MVP)** | **ECB** (Eurozone + ESRB) | Shared SDMX 2.1/3.0 engine (`pysdmx`) |
| **Phase 2** | **Bank of England (BoE)** + **Bundesbank**, **Norges Bank**, **BIS**, **Eurostat** | BoE IADB CSV adapter + shared SDMX engine |
| **Phase 3** | **SNB**, **Sveriges Riksbank**, **Banque de France**, **Banco de Portugal**, **Danmarks Nationalbank**, **NBP**, **CNB**, **OeNB**, **Banco de España**, **Banca d'Italia**, **NBB**, **DNB**, **Bank of Finland**, **MNB** | Native REST / Cube / Opendatasoft / PxWeb / XML adapters |

## Documentation

- [Architecture & Design](docs/DESIGN.md) — system layers, data model, caching, MCP surface contract, prior-art due diligence, and roadmap.
- [Central Bank Data Warehouses](docs/CENTRAL_BANKS.md) — detailed technical reference of all 20 target institutions (endpoints, protocols, auth, discovery, series keys, quirks).
- [Provider Capability Matrix](docs/PROVIDERS.md) — per-provider status, supported capabilities, and documented limits.
- [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

## License

Apache-2.0 — see [LICENSE](LICENSE).
