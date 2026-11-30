# Architecture & Design

This document specifies the architecture, data model, caching strategy, MCP tool surface, prior-art assessment, and phased delivery plan for `centralbank-data`.

---

## 1. Goals & Non-Goals

### Goals
1. **Library-first, multi-interface**: serve Python analytics/data pipelines, CLI scripts, and AI agents (via MCP) from a single synchronous core with no duplicated provider logic.
2. **Zero-bloat core**: `pip install centralbank-data` requires neither MCP nor pandas/polars; optional extras (`[mcp]`, `[pandas]`, `[polars]`, `[api]`) layer cleanly on top.
3. **Unified schema across heterogeneous central banks**: normalize SDMX 2.1/3.0, custom REST, Opendatasoft, PxWeb, and legacy CSV/XML warehouses into one `SeriesID`, one `Observation` model, and one metadata catalog.
4. **First-class metadata discovery**: maintain a local SQLite FTS5 catalog of dataflows, datasets, dimensions, and curated macro shortcuts so humans and LLMs can discover exact series without parsing megabytes of SDMX XML.
5. **Polite by construction**: one network boundary with host allowlists, per-provider pacing, conditional requests (`updatedAfter` / `ETag`), local caching, and circuit breakers.
6. **Public open-source quality**: Apache-2.0 licensed, offline-testable with synthetic fixtures, standalone Docker Compose + `uvx` ready, no proprietary dependencies.

### Non-Goals
- Real-time tick/intraday market data or paid vendor feeds (Bloomberg, Refinitiv, Haver).
- Forecasting, econometric modeling, or investment advice.
- Re-hosting full bulk mirrors of every central bank database in the repository (caches are local and populated on demand or via explicit `cbdata sync-catalog`).

---

## 2. Prior Art & Open-Source Due Diligence (2026-11-30)

Before designing `centralbank-data`, we audited the official MCP Registry (`registry.modelcontextprotocol.io`), GitHub, and PyPI for existing MCP servers and open-source libraries.

### Existing MCP Servers
- **Official central bank MCPs**: None exist from ECB, BoE, Bundesbank, SNB, Riksbank, Norges Bank, or BIS.
- **Community MCPs**:
  - `scka-de/ecb-mcp` (TypeScript, MIT, ★4, last push 2026-03) — dormant, TS-only, ECB-only, no Python SDK.
  - `moureauf/boe-mcp` (TypeScript, MIT, ★2, active) — well-packaged BoE IADB + MPC dates MCP, but TS-only and BoE-only.
  - `malkreide/swiss-snb-mcp` (Python, MIT, ★0) — SNB-only, no library core or multi-bank design.
  - `unicef-drp/sdmx-mcp` (Python, MIT, ★2) — generic SDMX registry explorer; no reusable Python SDK, no non-SDMX central banks, no local FTS catalog.
  - `Baffelan/sdmx-mcp-gateway` (Python, **no license**) — unusable for a public project.
  - `pipeworx-io/mcp-*` (JavaScript, MIT, ★0 each) — fragmented single-bank auto-generated packs (`bundesbank-de`, `riksbank-se`, `snb-ch`, `norges-bank`, `nationalbanken-dk`, `bdi-it`, `mnb-hu`), mostly narrow FX/policy-rate wrappers.
  - `AllRates-Today/central-bank-mcp` (TypeScript, MIT, ★1) — FX rates only.
  - `cyanheads/eurostat-mcp-server` (TypeScript, Apache-2.0, ★11) — mature Eurostat-only MCP; useful UX reference for catalog search.

**Conclusion on MCPs**: No existing server provides a unified, library-first Python platform across European + UK central banks.

### Open-Source Data Libraries
- **`bis-med-it/pysdmx`** (`pysdmx` v1.23.0, Apache-2.0, maintained by BIS engineers, 6 external PRs merged in 90 days): modern, typed SDMX 2.1 & 3.0 client with only 3 lightweight core dependencies (`httpx[http2]`, `msgspec`, `parsy`) and zero `pandas`/`lxml` tax. **Decision: leverage `pysdmx` as the SDMX protocol layer.**
- **`khaeru/sdmx`** (`sdmx1` v2.28.0, Apache-2.0): mature SDMX client with pre-wired `sources.json` for `ECB`, `BBK`, `BIS`, `NB`, `NBB`, `ESTAT`, but drags in `pandas`, `lxml`, and `requests`. **Decision: use its `sources.json` endpoints as reference; prefer `pysdmx` for the runtime stack.**
- **`LucaMingarelli/ecbdata`** (MIT, dormant since 2025-03): ~100 LOC ECB CSV wrapper; lacks metadata/dataflow discovery and multi-bank support.
- **`OpenBB-finance/OpenBB`**: `openbb-ecb` covers only a few hardcoded endpoints; heavy runtime (`openbb-core`, `fastapi`, `pandas`, `beautifulsoup4`) and missing BoE, Bundesbank, SNB, Riksbank, Norges Bank, etc. **Decision: do not build on OpenBB.**
- **`DBnomics`**: public aggregator with an **AGPL-3.0** Python client, refresh lag, and missing European CBs (SNB, Riksbank, Norges Bank, CNB). **Decision: do not depend on DBnomics; use only for cross-checking series definitions during development.**

---

## 3. Layered System Architecture

```text
+--------------------+  +------------------+  +------------------------+  +--------------------+
|   Python SDK       |  |    CLI (cbdata)  |  |  MCP Server (FastMCP)  |  | Optional HTTP API  |
|  (direct import)   |  |  (scripts/export)|  |  (stdio / Streamable)  |  | (non-Python apps)  |
+---------+----------+  +--------+---------+  +-----------+------------+  +---------+----------+
          |                      |                        |                         |
          +----------------------+------------+-----------+-------------------------+
                                              |
                                              v
                  +-------------------------------------------------------+
                  |        CentralBankService (synchronous core)          |
                  |  • Provider registry & TOML definitions               |
                  |  • Canonical indicator resolver (aliases -> SeriesID) |
                  |  • Catalog search (SQLite FTS5)                       |
                  |  • Observation query, frequency/date normalization    |
                  |  • Local cache & incremental refresh                  |
                  +---------------------------+---------------------------+
                                              |
                         +--------------------+--------------------+
                         |                                         |
                         v                                         v
          +-------------------------------+       +--------------------------------+
          |  Shared SDMX 2.1/3.0 Engine   |       |    Native Provider Adapters    |
          |  (powered by pysdmx)          |       |  • BoE IADB CSV + Catalog      |
          |  • ECB / ESRB                 |       |  • SNB Cube REST/CSV           |
          |  • Deutsche Bundesbank (BBK)  |       |  • Sveriges Riksbank SWEA      |
          |  • Norges Bank (NB)           |       |  • Banque de France ODS v2.1   |
          |  • BIS                        |       |  • Banco de Portugal BPstat    |
          |  • Eurostat (ESTAT)           |       |  • Danmarks Nationalbank PxWeb |
          |  • NBB (.Stat)                |       |  • NBP, CNB, OeNB, BdE, BdI    |
          +---------------+---------------+       +----------------+---------------+
                          |                                        |
                          +-------------------+--------------------+
                                              |
                                              v
                  +-------------------------------------------------------+
                  |  Network Transport Boundary (single httpx module)     |
                  |  • Host allowlist per provider (from TOML)            |
                  |  • Per-provider token-bucket pacing                   |
                  |  • Retry with Retry-After + persisted circuit breaker |
                  |  • Zero credentials / strict redirect validation      |
                  +-------------------------------------------------------+
```

### Package Layout

```text
src/centralbank_data/
  __init__.py               # Public Python SDK exports
  models.py                 # Frozen dataclasses: SeriesID, Observation, SeriesData, DatasetInfo, etc.
  errors.py                 # Closed error taxonomy (CentralBankError + PublicErrorCode)
  transport.py              # THE ONLY module allowed to perform network I/O
  cache.py                  # SQLite FTS5 catalog + observation cache + Parquet export helper
  indicators.py             # Canonical cross-bank indicator aliases (TOML-backed)
  service.py                # Synchronous CentralBankService facade
  providers/
    base.py                 # Provider Protocol + capability Protocols
    registry.py             # Explicit provider registration map (validated against TOML)
    sdmx_engine.py          # Shared SDMX 2.1/3.0 adapter built on pysdmx + transport
    ecb.py                  # ECB (+ ESRB) provider
    boe.py                  # Bank of England IADB provider (Phase 2)
    ...
  provider_definitions/
    ecb.toml                # Host allowlist, rate limits, SDMX agency, canary series, curated datasets
    ...
  cli/
    main.py                 # Optional CLI adapter (`cbdata`)
  mcp/
    server.py               # Optional FastMCP 4 adapter (stdio + Streamable HTTP)
    schemas.py              # Open Pydantic output models + error envelopes
```

---

## 4. Core Data Model

### 4.1 Unified `SeriesID`

Every series across every central bank has one canonical identifier:

```text
<provider>:<dataset>:<series_key>
```

Examples:
- `ecb:FM:B.U2.EUR.4F.KR.DFR.LEV` — ECB Deposit Facility Rate
- `ecb:EXR:D.USD.EUR.SP00.A` — ECB daily EUR/USD reference rate
- `ecb:ICP:M.U2.N.000000.4.ANR` — Eurozone HICP inflation (YoY)
- `boe:IADB:IUDBEDR` — Bank of England Bank Rate
- `boe:IADB:IUDSOIA` — UK SONIA overnight rate
- `bbk:BBEX3:D.USD.EUR.BB.AC.000` — Bundesbank EUR/USD
- `snb:snbgwdzid:D0=LZ` — SNB policy rate
- `riksbank:SWEA:SECBREPOEFF` — Riksbank policy rate
- `nb:EXR:B.USD.NOK.SP` — Norges Bank USD/NOK
- `bis:WS_CBPOL:D.XM` — BIS Euro Area policy rate

### 4.2 Normalized `Observation` & `SeriesData`

```python
@dataclass(frozen=True, slots=True)
class Observation:
    period: str                 # Normalized period: "2026-11-27", "2026-11", "2026-Q3", "2026"
    date: datetime.date         # Period end date (or exact date for daily/business) for uniform sorting
    value: float | None         # None for missing/suppressed observations
    status: str | None = None   # SDMX OBS_STATUS (e.g. "A" normal, "P" provisional, "B" break, "E" estimated)

@dataclass(frozen=True, slots=True)
class SeriesData:
    series_id: str              # Canonical "<provider>:<dataset>:<key>"
    provider: str               # "ecb", "boe", "snb", ...
    dataset: str                # "FM", "IADB", ...
    key: str                    # Provider-native series key
    title: str                  # Human-readable series title
    frequency: str              # "D", "B", "W", "M", "Q", "S", "A"
    unit: str | None            # "% per annum", "EUR", "Index 2015=100", etc.
    unit_multiplier: int        # Power of 10 (0 = units, 6 = millions)
    source_url: str             # Canonical human-verifiable URL
    last_updated: str | None    # ISO 8601 timestamp if reported by provider
    observations: tuple[Observation, ...]
```

### 4.3 Canonical Cross-Bank Indicators

To enable one-call cross-bank comparisons (and shield downstream code from memorizing bank-specific codes), `indicators.toml` maps canonical macro concepts to concrete `SeriesID`s per provider:

| Canonical Indicator | ECB | BoE | SNB | Riksbank | Norges Bank |
|---|---|---|---|---|---|
| `policy_rate` | `ecb:FM:B.U2.EUR.4F.KR.DFR.LEV` | `boe:IADB:IUDBEDR` | `snb:snbgwdzid:...` | `riksbank:SWEA:SECBREPOEFF` | `nb:IR:...` |
| `overnight_rate` | `ecb:EST:B.EU000A2X2A25.WT` (€STR) | `boe:IADB:IUDSOIA` (SONIA) | `snb:snbz repo:SARON` | `riksbank:SWEA:SWESTR` | `nb:IR:NOWA` |
| `fx_eur_usd` / `fx_spot` | `ecb:EXR:D.USD.EUR.SP00.A` | `boe:IADB:XUDLUSS` | `snb:devkum:...` | `riksbank:SWEA:SEKUSDPMI` | `nb:EXR:B.USD.NOK.SP` |
| `cpi_yoy` | `ecb:ICP:M.U2.N.000000.4.ANR` | *(ONS / BoE)* | *(BFS / SNB)* | *(SCB / Riksbank)* | *(SSB / NB)* |
| `gov_yield_10y` | `ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y` | `boe:IADB:IUDMNPY` | `snb:rendoblim:...` | `riksbank:SWEA:SEGVB10Y` | `nb:IR:B.GBN.10Y` |

*(Exact non-ECB series keys are verified during each provider's implementation phase and pinned in offline contract fixtures.)*

---

## 5. Metadata Catalog & Caching Strategy

### Local SQLite Store (`~/.cache/centralbank-data/store.sqlite` or `$CENTRALBANK_DATA_DIR`)

1. **Metadata Catalog (`datasets`, `codelists`, `curated_series` + FTS5 virtual table)**:
   - Synced on demand (`cbdata sync-catalog --provider ecb`) or lazily on first search.
   - Ships with a **bundled curated seed catalog** (top ~150 ECB/BoE/European headline series: policy rates, €STR/SONIA/SARON, HICP, M1/M3, FX, yield curves, bank lending rates) so `search_series()` works **instantly out of the box** even before a full dataflow sync.
   - For SDMX providers, `sync-catalog` fetches `dataflow?detail=allstubs` (~100 KB for ECB's ~100 dataflows) and caches `datastructure` + `codelist` lazily per dataset when `describe_dataset()` is called.
2. **Observation Cache (`observations`, `series_meta`)**:
   - TTL by frequency: daily/business (`6h`), weekly (`24h`), monthly/quarterly/annual (`72h`), overridable with `refresh=True` or `max_age`.
   - Incremental sync: for SDMX providers supporting `updatedAfter` (ECB, BIS, Eurostat), only observations modified since the cached `last_updated` timestamp are fetched.
   - Export helpers: `service.to_parquet(series_ids, path)` and `service.to_csv(series_ids, path)` for downstream batch consumers.

---

## 6. Network Boundary & Provider Hygiene

- **Single network module (`transport.py`)**: statically verified by `tests/test_safety.py` that no other module imports `httpx`, `urllib`, or `requests`.
- **Host allowlist**: every provider's TOML file declares exact allowed hostnames; redirects to off-allowlist hosts are refused.
- **Polite pacing**: token-bucket limiter per provider (default ≤ 1–2 req/s, configurable per provider TOML) and concurrency cap.
- **Circuit breaker**: consecutive `429`/`5xx` failures trip a persisted cooldown breaker (honoring `Retry-After`), failing fast with `rate_limited` rather than hammering public statistical servers.
- **No scraping of auth-gated portals**: all supported endpoints are public, official statistical APIs.

---

## 7. Multi-Interface Consumption

### A. Python SDK (for other repositories & pipelines)

```python
from centralbank_data import CentralBankService

cb = CentralBankService()

# 1. Search by plain English (curated + synced catalog)
hits = cb.search("euro area deposit facility rate", provider="ecb")

# 2. Fetch by canonical alias or exact SeriesID
dfr = cb.get_series("ecb:FM:B.U2.EUR.4F.KR.DFR.LEV", start="2022-01-01")
rates = cb.compare("policy_rate", providers=["ecb", "boe", "snb", "riksbank"])

# 3. Optional DataFrame / Parquet export
df = dfr.to_pandas()  # requires [pandas]
```

### B. CLI (`cbdata`)

```bash
cbdata providers
cbdata search "yield curve 10y" --provider ecb
cbdata describe ecb:YC
cbdata fetch ecb:EXR:D.USD.EUR.SP00.A --start 2025-01-01 --format csv
cbdata sync-catalog --provider ecb
```

### C. MCP Server (`centralbank-data[mcp]`)

All tools are **R0 read-only** (`readOnlyHint=True`, `destructiveHint=False`, `idempotentHint=True`), built on FastMCP 4 targeting MCP `2026-07-28` over stdio and stateless Streamable HTTP (`host_origin_protection=True`).

| Tool | Purpose | Output Budget |
|---|---|---|
| `cb_list_providers` | List enabled central banks, protocol, capabilities, catalog/cache status | Compact JSON + summary table |
| `cb_search_series` | Full-text search across curated indicators & synced dataflows/datasets | Top `limit` (default 15, max 50) with exact `series_id`s |
| `cb_describe_dataset` | Return dataset dimensions and top/filtered allowed codes (never dumps full multi-MB XML) | Filtered dimension table + `next_cursor` |
| `cb_get_series` | Fetch observations for 1–10 `series_id`s (`start`, `end`, `last_n`, `response_format="concise"\|"detailed"`) | Concise summary stats + bounded observation rows |
| `cb_compare_indicators` | Fetch one canonical indicator (e.g. `policy_rate`) across multiple central banks in a single call | Aligned latest values + recent history |
| `cb_status` | Provider health, cache freshness, rate-limit budgets, breaker state (`check=False` default) | Structured status object |

**MCP Contract Rules:**
- Every error returns a closed JSON envelope (`code`, `retryable`, `retry_after_seconds`, `action`, `next_step`) with `mask_error_details=True`.
- Provider text (dataset titles, notes) is sanitized of control/ANSI characters and treated as untrusted data in server instructions.
- Golden tool-definition snapshot + `tools/list` byte-budget test in CI.
- Multi-user ready in HTTP mode: per-caller isolated state/cursors when behind an OAuth/gateway boundary, while sharing the read-only public data cache safely.

---

## 8. Phased Implementation Roadmap

### Phase 0 — Repository, Architecture & Warehouse Documentation *(current)*
- Public repo `benjamin-di/centralbank-data` (Apache-2.0)
- `docs/DESIGN.md`, `docs/CENTRAL_BANKS.md`, `docs/PROVIDERS.md`

### Phase 1 — Core + SDMX Engine + ECB (MVP)
- `models.py`, `errors.py`, `transport.py` (allowlist, pacing, breaker), `cache.py` (SQLite FTS5 + observation cache)
- `providers/sdmx_engine.py` built on `pysdmx` (supporting SDMX 2.1 dataflows, datastructures, codelists, CSV/JSON observations, `updatedAfter`)
- `providers/ecb.py` + `provider_definitions/ecb.toml` + curated ECB macro catalog (policy rates, €STR, HICP, EXR, YC, BSI, MIR, MNA, ICP, FM, ESRB)
- Python SDK, `cbdata` CLI, and FastMCP 4 MCP server
- Offline test suite (`make check`: ruff, mypy, pytest on recorded/synthetic fixtures, safety & MCP wire tests)

### Phase 2 — UK (BoE) + SDMX-Native European Quick Wins
- `providers/boe.py` (Bank of England IADB CSV adapter + curated BoE series catalog + MPC schedule metadata)
- SDMX-native providers riding on `sdmx_engine.py`: **Deutsche Bundesbank (`bbk`)**, **Norges Bank (`nb`)**, **BIS (`bis`)**, **Eurostat (`estat`)**
- Cross-bank `compare()` for `policy_rate`, `overnight_rate`, `fx_spot`, `gov_yield_10y`

### Phase 3 — Remaining European Central Banks
- **Tier 3A (clean modern REST/Cube APIs)**: Swiss National Bank (`snb`), Sveriges Riksbank (`riksbank`), Banque de France (`bdf`), Banco de Portugal (`bportugal`), Danmarks Nationalbank (`nationalbanken`)
- **Tier 3B (specialized/regional APIs)**: NBP (`nbp`), CNB (`cnb`), OeNB (`oenb`), Banco de España (`bde`), Banca d'Italia (`bdi`), NBB (`nbb`), DNB (`dnb`), Bank of Finland (`bof`), MNB (`mnb`)
