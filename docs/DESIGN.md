# Architecture & Design

This document specifies the architecture, data model, caching & revision semantics, MCP tool surface, prior-art/prototype evidence, and phased delivery plan for `centralbank-data`.

---

## 1. Goals & Non-Goals

### Goals
1. **Library-first, multi-interface**: serve Python analytics/data pipelines, CLI scripts, and AI agents (via MCP) from a single synchronous core with no duplicated provider logic.
2. **Zero-bloat core**: `pip install centralbank-data` requires **only `httpx[http2]` and `defusedxml`** — no MCP, `pandas`, `polars`, `pyarrow`, or `lxml` in the core package. Optional extras (`[mcp]`, `[pandas]`, `[polars]`, `[parquet]`) layer cleanly on top.
3. **Unified schema across heterogeneous central banks**: normalize SDMX 2.1/3.0, custom REST, Opendatasoft, StatBank/PxWeb, and legacy CSV/XML warehouses into one `SeriesID`, one `Observation` model, and one metadata catalog.
4. **First-class metadata discovery**: maintain a local SQLite FTS5 catalog of dataflows, datasets, dimensions, and curated macro shortcuts so humans and LLMs can discover exact series without parsing megabytes of SDMX XML.
5. **Polite by construction**: one network boundary (`transport.py`) with TOML-pinned host allowlists, per-provider pacing, conditional requests (`updatedAfter` / `ETag`), local caching, and circuit breakers.
6. **Public open-source quality**: Apache-2.0 licensed, offline-testable with synthetic/recorded fixtures, standalone Docker Compose + `uvx` ready, no proprietary dependencies.

### Non-Goals
- Real-time tick/intraday market data or paid vendor feeds (Bloomberg, Refinitiv, Haver).
- Bypassing WAF/bot-protection walls (e.g., Akamai 403 on DNB web search or TCP resets on NBB) — we use only official, public statistical endpoints.
- Forecasting, econometric modeling, or investment advice.
- Bundling full bulk mirrors of every central bank database in the package (caches are local and populated on demand or via explicit `cbdata sync-catalog`).

---

## 2. Prior Art & Empirical Prototype Findings (2026-11-30)

Before locking this architecture, we audited the MCP Registry, GitHub, and PyPI, and ran live prototypes against every targeted central bank API.

### Existing MCP Servers
- **Official central bank MCPs**: None exist from ECB, BoE, Bundesbank, SNB, Riksbank, Norges Bank, or BIS.
- **Community MCPs**:
  - `scka-de/ecb-mcp` (TS, MIT, ★4, dormant since 2026-03) — ECB-only, TS-only, no Python SDK.
  - `moureauf/boe-mcp` (TS, MIT, ★2, active) — well-packaged BoE IADB + MPC dates MCP; TS-only and BoE-only.
  - `malkreide/swiss-snb-mcp` (Python, MIT, ★0) — SNB-only, no multi-bank architecture or cache core.
  - `unicef-drp/sdmx-mcp` (Python, MIT, ★2) — generic SDMX registry browser; no reusable Python SDK, no non-SDMX banks, no FTS catalog.
  - `Baffelan/sdmx-mcp-gateway` (Python, **no license**) — legally unusable.
  - `pipeworx-io/mcp-*` (JS, MIT, ★0 each) — fragmented single-bank packs mostly covering narrow FX/policy rates.
  - `AllRates-Today/central-bank-mcp` (TS, MIT, ★1) — FX-only.
  - `cyanheads/eurostat-mcp-server` (TS, Apache-2.0, ★11) — mature Eurostat-only MCP; good UX reference for catalog search.

**Conclusion on MCPs**: No existing project provides a unified, library-first Python platform across European + UK central banks.

### Open-Source Data Libraries — Why We Own the SDMX Layer
We initially considered depending on `pysdmx` (`bis-med-it/pysdmx`, Apache-2.0) or `sdmx1` (`khaeru/sdmx`, Apache-2.0), and tested `pysdmx` empirically:
- **Prototype finding (falsified `pysdmx` as a lightweight core dep):** Base `pysdmx` cannot parse SDMX data or XML structures at all — calling `pysdmx.io.csv` raises `ImportError: The 'data' extra is required`. Installing `pysdmx[data,xml]` pulls in **`pandas` (11.4 MiB) + `pyarrow` (47.8 MiB) + `lxml` (5.0 MiB) + `xmltodict` + `sdmxschemas`** (~65+ MiB of C-extensions), directly violating our zero-bloat core goal.
- **`sdmx1`** similarly requires `pandas` + `lxml` + `requests`.
- **`OpenBB`** (`openbb-ecb`) covers only a handful of hardcoded ECB endpoints and pulls in `openbb-core`, `fastapi`, `pandas`, `beautifulsoup4`, `diskcache`.
- **`DBnomics`** Python client is **AGPL-3.0**, introduces third-party refresh lag, and misses SNB, Riksbank, Norges Bank, and CNB.

**Empirical proof for a zero-dep SDMX engine:** A ~60-line prototype using only **`defusedxml` + stdlib `csv` + `json` over `httpx[http2]`** successfully fetched and parsed dataflows and observations across all 5 SDMX hubs live on 2026-11-30:
- **ECB** (`dataflow/all`): `215` dataflows (`78 KB` XML), plus CSV observations for `EXR`, `FM` (DFR/MRO/MLF), `EST` (€STR), `YC` (10Y), `ICP` (HICP), and `updatedAfter` incremental queries.
- **Bundesbank** (`metadata/dataflow/BBK`): `94` dataflows (`44 KB` XML), plus `format=sdmx_csv` (`;` delimiter). *(Note: Bundesbank returns `406` on SDMX-JSON.)*
- **Norges Bank** (`dataflow/NB`): `24` dataflows (`10 KB` XML), plus `format=csv` (`;` delimiter) for `EXR` and `IR`.
- **BIS** (`api/v2/structure/dataflow/BIS`): `29` dataflows (`15 KB` JSON), plus `format=csv` for `WS_CBPOL`.
- **Eurostat** (`dataflow/ESTAT`): `8,167` dataflows (`7.08 MB` XML — must be lazy/opt-in!), plus `format=SDMX-CSV` for `prc_hicp_manr`.

**Decision:** Own a compact, well-tested **`sdmx_engine.py`** (~200–300 LOC) built directly on `defusedxml` + stdlib `csv`/`json` + `transport.py`. Zero heavy transitive dependencies, 100% control over `transport.py` (no hidden HTTP calls inside third-party SDKs), and trivial handling of bank-specific SDMX dialects.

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
                  |  • Observation query, date/unit normalization         |
                  |  • Revision-aware local cache & incremental refresh   |
                  +---------------------------+---------------------------+
                                              |
                         +--------------------+--------------------+
                         |                                         |
                         v                                         v
          +-------------------------------+       +--------------------------------+
          |  Shared SDMX 2.1/3.0 Engine   |       |    Native Provider Adapters    |
          |  (defusedxml + stdlib csv)    |       |  • BoE IADB CSV + TT metadata  |
          |  • ECB (215 dataflows)        |       |  • SNB Cube REST/CSV           |
          |  • Deutsche Bundesbank (BBK)  |       |  • Sveriges Riksbank (SWEA +   |
          |  • Norges Bank (NB)           |       |    SWESTR)                     |
          |  • BIS (SDMX v2)              |       |  • Banque de France (ODS v2.1) |
          |  • Eurostat (ESTAT, lazy)     |       |  • Banco de Portugal (BPstat)  |
          +---------------+---------------+       |  • Danmarks Nationalbank (DK)  |
                          |                       |  • Narrow FX/Rate adapters     |
                          |                       |    (NBP, CNB, BdI, BoF, OeNB)  |
                          |                       +----------------+---------------+
                          +-------------------+--------------------+
                                              |
                                              v
                  +-------------------------------------------------------+
                  |  Network Transport Boundary (single httpx module)     |
                  |  • Host allowlist per provider (from TOML)            |
                  |  • Per-provider token-bucket pacing                   |
                  |  • Retry with Retry-After + persisted circuit breaker |
                  |  • Strict redirect validation & charset handling      |
                  +-------------------------------------------------------+
```

### Package Layout

```text
src/centralbank_data/
  __init__.py               # Public Python SDK exports
  models.py                 # Frozen dataclasses: SeriesID, Observation, SeriesData, DatasetInfo, DimensionInfo
  errors.py                 # Closed error taxonomy (CentralBankError + PublicErrorCode)
  transport.py              # THE ONLY module allowed to perform network I/O
  cache.py                  # SQLite FTS5 catalog + revision-aware observation cache + CSV/Parquet export
  indicators.py             # Canonical cross-bank indicator aliases (TOML-backed)
  service.py                # Synchronous CentralBankService facade
  providers/
    base.py                 # Provider Protocol + optional capability Protocols
    registry.py             # Explicit registration map (startup fails if TOML & code disagree)
    sdmx_engine.py          # Shared SDMX 2.1/3.0 parser & query builder (defusedxml + csv/json)
    ecb.py                  # ECB provider (Phase 1)
    boe.py                  # Bank of England IADB provider (Phase 2)
    ...
  provider_definitions/
    ecb.toml                # Host allowlist, rate budget, SDMX dialect, canary series, curated seed
    ...
  cli/
    main.py                 # Optional CLI adapter (`cbdata`)
  mcp/
    server.py               # Optional FastMCP 4 adapter (stdio + Streamable HTTP)
    schemas.py              # Open Pydantic output models + closed error envelopes
```

---

## 4. Core Data Model

### 4.1 Unified `SeriesID`

Every series across every central bank has one canonical identifier:

```text
<provider>:<dataset>:<series_key>
```

Validations: `provider` is lowercase `[a-z0-9_]+`; `dataset` is the bank's dataflow/cube/table ID; `series_key` is the exact provider-native key (preserving case and dots/equals).

### 4.2 Normalized `Observation` & `SeriesData`

```python
@dataclass(frozen=True, slots=True)
class Observation:
    period: str                 # Normalized period: "2026-11-27", "2026-11", "2026-Q3", "2026"
    date: datetime.date         # Period end date (or exact date for daily/business) for uniform sorting
    value: float | None         # None for missing/suppressed ("", "..", "NaN", "M")
    status: str | None = None   # SDMX OBS_STATUS ("A" normal, "P" provisional, "B" break, "E" estimated)

@dataclass(frozen=True, slots=True)
class SeriesData:
    series_id: str              # Canonical "<provider>:<dataset>:<key>"
    provider: str               # "ecb", "boe", "bbk", "snb", ...
    dataset: str                # "FM", "IADB", "BBEX3", ...
    key: str                    # Provider-native series key
    title: str                  # Human-readable series title (sanitized)
    frequency: str              # "D", "B", "W", "M", "Q", "S", "A"
    unit: str | None            # "% per annum", "EUR", "Index 2015=100", etc.
    unit_multiplier: int        # Power of 10 (0 = units, 6 = millions)
    source_url: str             # Canonical human-verifiable URL
    last_updated: str | None    # ISO 8601 timestamp if reported by provider
    fetched_at: str             # ISO 8601 UTC timestamp of retrieval
    attributes: dict[str, str]  # Extra provider-native metadata (e.g. DECIMALS, COLLECTION, TITLE_COMPL)
    observations: tuple[Observation, ...]
```

**Date Normalization Contract:**
- `YYYY-MM-DD` → exact `date`
- `DD Mon YYYY` (BoE IADB, e.g. `02 Jan 2026`) → `period="2026-01-02"`, `date=date(2026, 1, 2)`
- `YYYY-MM` → `period="YYYY-MM"`, `date=last_day_of_month`
- `YYYY-Q[1-4]` → `period="YYYY-Qn"`, `date=last_day_of_quarter`
- `YYYY-S[1-2]` → `period="YYYY-Sn"`, `date=Jun 30 / Dec 31`
- `YYYY` → `period="YYYY"`, `date=date(YYYY, 12, 31)`

### 4.3 Live-Verified Canonical Cross-Bank Indicators

All keys below were verified live against official endpoints on **2026-11-30**:

| Canonical Indicator | ECB | Bank of England | SNB | Sveriges Riksbank | Norges Bank | BIS (Harmonized) |
|---|---|---|---|---|---|---|
| `policy_rate` | `ecb:FM:B.U2.EUR.4F.KR.DFR.LEV` (DFR; also `MRR_FR`, `MLFR`) | `boe:IADB:IUDBEDR` | `snb:snbgwdzid:D0=LZ` | `riksbank:SWEA:SECBREPOEFF` | `nb:IR:B.KPRA.SD.` | `bis:WS_CBPOL:D.XM` (and `D.GB`, `D.CH`, `D.SE`, `D.NO`) |
| `overnight_rate` | `ecb:EST:B.EU000A2X2A25.WT` (€STR) | `boe:IADB:IUDSOIA` (SONIA) | `snb:snbgwdzid:D0=SARON` (SARON) | `riksbank:SWESTR:SWESTR` (SWESTR) | `nb:IR:B.NOWA.R.` *(verify in Ph.2)* | — |
| `fx_spot` | `ecb:EXR:D.USD.EUR.SP00.A` | `boe:IADB:XUDLUSS` | `snb:devkum:D0=M0,D1=...` | `riksbank:SWEA:SEKUSDPMI` | `nb:EXR:B.USD.NOK.SP` | `bis:WS_XRU:...` |
| `gov_yield_10y` | `ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y` | `boe:IADB:IUDMNPY` | `snb:rendoblim:D0=D0_0` | `riksbank:SWEA:SEGVB10YC` | *(verify in Ph.2)* | — |
| `cpi_yoy` | `ecb:ICP:M.U2.N.000000.4.ANR` | *(ONS; BIS `WS_LONG_CPI`)* | *(BFS; BIS `WS_LONG_CPI`)* | *(SCB; BIS `WS_LONG_CPI`)* | *(SSB; BIS `WS_LONG_CPI`)* | `bis:WS_LONG_CPI:...` |

---

## 5. Metadata Catalog, Caching & Revision Semantics

### Local SQLite Store (`~/.cache/centralbank-data/store.sqlite` or `$CENTRALBANK_DATA_DIR`)

1. **Metadata Catalog (`datasets`, `codelists`, `curated_series` + FTS5 virtual table)**:
   - Ships with a **bundled curated seed catalog** (top ~150 headline series across ECB, BoE, Bundesbank, SNB, Riksbank, Norges Bank, BIS) so `search()` works **instantly with zero network calls**.
   - **Size-aware catalog sync**:
     - Small catalogs (**ECB** `78 KB / 215 dataflows`, **BBK** `44 KB / 94`, **NB** `10 KB / 24`, **BIS** `15 KB / 29`, **Riksbank** `117 series`) sync in <1 second.
     - Huge catalogs (**Eurostat** `7.08 MB / 8,167 dataflows`, **Banque de France** `42,804 datasets`) are **never** synced automatically; they use on-demand remote search or explicit `cbdata sync-catalog --provider estat`.
   - `datastructure` + `codelist` XMLs are fetched and cached **lazily per dataset** on first `describe_dataset()` call (e.g. ECB `ECB_EXR1` DSD is `481 KB`).

2. **Revision-Aware Observation Cache (`observations`, `series_meta`)**:
   - Primary key: `(series_id, period)`.
   - **Upsert, never blind-append**: macroeconomic series (HICP, GDP, M3) are routinely revised retroactively. When `updatedAfter` (ECB, BIS, Eurostat) or a refreshed window returns changed historical values, rows are upserted on `(series_id, period)` and `series_meta.last_updated` advances.
   - **TTL by frequency**: daily/business (`6h`), weekly (`24h`), monthly/quarterly/annual (`72h`), overridable via `refresh=True` or `max_age_seconds`.
   - **Export helpers**: `to_csv(path)` (core, zero extra deps) and `to_parquet(path)` (optional `[parquet]` extra) for downstream batch pipelines (`eod-market-data`, `fhs-market-risk`, `callable-bond-analytics`, etc.).

---

## 6. Network Boundary & Provider Hygiene

- **Single network module (`transport.py`)**: statically verified by `tests/test_safety.py` that no other module imports `httpx`, `urllib`, or `requests`.
- **Host allowlist**: every `provider_definitions/<key>.toml` declares exact allowed hostnames; redirects to off-allowlist hosts are refused.
- **Polite pacing**: token-bucket limiter per provider (default ≤ 1–2 req/s; Riksbank anonymous tier ≤ 4 req/min) and concurrency cap of 1 in-flight request per host.
- **Circuit breaker**: consecutive `429`/`5xx` failures trip a persisted cooldown breaker (honoring `Retry-After`), failing fast with `rate_limited`.
- **Charset & BOM normalization**: transport handles UTF-8 BOM (`\ufeff` on Bundesbank/SNB CSVs) and BOM-less UTF-16LE (Bank of Finland `referencerates/v2`).

---

## 7. Multi-Interface Consumption

### A. Python SDK (for other repositories & pipelines)

```python
from centralbank_data import CentralBankService

cb = CentralBankService()

# 1. Instant search across curated + synced catalog
hits = cb.search("deposit facility rate", provider="ecb")

# 2. Fetch by SeriesID (revision-aware cache)
dfr = cb.get_series("ecb:FM:B.U2.EUR.4F.KR.DFR.LEV", start="2022-01-01")

# 3. Cross-bank comparison by canonical indicator
rates = cb.compare("policy_rate", providers=["ecb", "boe", "snb", "riksbank", "nb"])

# 4. Optional DataFrame / Parquet export
df = dfr.to_pandas()  # requires [pandas]
```

### B. CLI (`cbdata`)

```bash
cbdata providers
cbdata search "yield curve 10y" --provider ecb
cbdata describe ecb:YC
cbdata fetch ecb:EXR:D.USD.EUR.SP00.A --start 2025-01-01 --format csv
cbdata compare policy_rate --providers ecb,boe,snb,riksbank,nb
cbdata sync-catalog --provider ecb
```

### C. MCP Server (`centralbank-data[mcp]`)

All tools are **R0 read-only** (`readOnlyHint=True`, `destructiveHint=False`, `idempotentHint=True`), built on FastMCP 4 targeting MCP `2026-07-28` over stdio and stateless Streamable HTTP (`host_origin_protection=True`).

| Tool | Purpose | Output Budget |
|---|---|---|
| `cb_list_providers` | List enabled central banks, protocol, scope (full vs narrow), cache/catalog status | Compact JSON + summary table |
| `cb_search_series` | Full-text search across curated indicators & synced dataflows/datasets | Top `limit` (default 15, max 50) with exact `series_id`s |
| `cb_describe_dataset` | Return dataset dimensions and top/filtered allowed codes (never dumps raw multi-MB XML) | Filtered dimension table + `next_cursor` |
| `cb_get_series` | Fetch observations for 1–10 `series_id`s (`start`, `end`, `last_n`, `response_format="concise"\|"detailed"`) | Summary stats (latest, min, max, count) + bounded rows |
| `cb_compare_indicators` | Fetch one canonical indicator (`policy_rate`, `overnight_rate`, `fx_spot`, `gov_yield_10y`, `cpi_yoy`) across multiple banks | Aligned latest values + recent history |
| `cb_status` | Provider health, cache freshness, rate-limit budgets, breaker state (`check=False` default) | Structured status object |

**MCP Contract Rules:**
- Closed JSON error envelope (`code`, `retryable`, `retry_after_seconds`, `action`, `next_step`) with `mask_error_details=True`.
- Provider-supplied strings (titles, footnotes) are stripped of control/ANSI characters and declared as untrusted data in server instructions.
- Golden tool-definition snapshot + `tools/list` byte-budget test in CI.
- Multi-user ready in HTTP mode: per-caller isolated cursors/audit when behind an OAuth/gateway boundary, sharing the read-only public observation cache safely.

---

## 8. Phased Implementation Roadmap

### Phase 0 — Repository, Architecture & Live-Verified Warehouse Docs *(complete)*
- Public repo `benjamin-di/centralbank-data` (Apache-2.0)
- `docs/DESIGN.md`, `docs/CENTRAL_BANKS.md`, `docs/PROVIDERS.md`

### Phase 1 — Core + Zero-Dep SDMX Engine + ECB (MVP)
- `models.py`, `errors.py`, `transport.py` (allowlist, pacing, breaker), `cache.py` (SQLite FTS5 + revision-aware observation cache)
- `providers/sdmx_engine.py` (`defusedxml` + stdlib `csv`/`json`; dataflows, lazy DSD/codelists, observations, `updatedAfter`)
- `providers/ecb.py` + `provider_definitions/ecb.toml` + curated ECB macro seed (`FM`, `EST`, `EXR`, `YC`, `ICP`, `BSI`, `MIR`, `BLS`, `MNA`, `ILM`, `CBD2`)
- Python SDK, `cbdata` CLI, and FastMCP 4 MCP server
- Offline CI gate (`make check`: ruff, mypy `--strict`, pytest on recorded/synthetic fixtures, safety & MCP wire tests)

### Phase 2 — UK (BoE) + SDMX-Native European Quick Wins
- `providers/boe.py` (BoE IADB CSV with `CSVF=TT` title parsing + curated BoE series catalog)
- SDMX-native providers riding on `sdmx_engine.py`: **Deutsche Bundesbank (`bbk`)**, **Norges Bank (`nb`)**, **BIS (`bis`)**, **Eurostat (`estat`, lazy catalog)**
- Cross-bank `compare()` across ECB, BoE, Bundesbank, Norges Bank, BIS

### Phase 3A — Clean Modern Non-SDMX European Warehouses
- **SNB (`snb`)** — Cube REST/CSV (`snbgwdzid`, `rendoblim`, `devkum`, `zirepo`, `snboffzisa`, `zimoma`)
- **Sveriges Riksbank (`riksbank`)** — SWEA v1 + SWESTR v1 REST JSON
- **Banque de France (`bdf`)** — Opendatasoft Explore API v2.1 (remote search + records)
- **Banco de Portugal (`bportugal`)** — BPstat REST JSON / JSON-stat 2.0
- **Danmarks Nationalbank (`nationalbanken`)** — `DN*` tables on StatBank API v1 (`api.statbank.dk`)

### Phase 3B — Narrow / Specialized European Adapters
- **NBP (`nbp`)** (FX/gold with 367-day chunking), **CNB (`cnb`)** (FX/PRIBOR), **Banca d'Italia (`bdi`)** (FX REST v1.0), **Bank of Finland (`bof`)** (FX UTF-16LE JSON), **OeNB (`oenb`)** (ISAweb XML), **MNB (`mnb`)** (SOAP FX)

### Deferred / Blocked by Upstream WAF or Undocumented Catalogs
- **NBB (`nbb`)**: `stat.nbb.be` currently resets TCP connections (`Connection reset by peer`) from automated clients.
- **DNB (`dnb`)**: `data.dnb.nl` / `developer.dnb.nl` fail DNS, `www.dnb.nl` returns Akamai `403 Access Denied`, and `api.dnb.nl` requires an undocumented APIM subscription key.
- **Banco de España (`bde`)**: `app.bde.es/bierest` is live and keyless, but requires exact internal series codes with no verified public catalog endpoint yet (macro series remain available via ECB & BIS).
