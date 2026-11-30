# Architecture & Design

This document specifies the architecture, data model, caching strategy, CLI & MCP contracts, verification bar, prior-art/prototype evidence, and phased delivery plan for `centralbank-data`.

---

## 1. Goals & Non-Goals

### Goals
1. **Library-first, multi-interface**: serve Python analytics/data pipelines, CLI scripts, and AI agents (via MCP) from a single synchronous core with no duplicated provider logic.
2. **Zero-bloat core**: `pip install centralbank-data` requires **only `httpx` and `defusedxml`** — no MCP, `pandas`, `polars`, `pyarrow`, or `lxml` in the core package. `[mcp]` is an optional extra; DataFrame/Parquet extras will be added only when a real downstream consumer asks.
3. **Unified schema across heterogeneous central banks**: normalize SDMX 2.1/3.0 dialects, Bank of England IADB CSV, and non-Eurozone REST/Cube/StatBank warehouses into one exact-key `SeriesID`, one `Observation` model, and one SQLite FTS5 catalog.
4. **First-class metadata discovery**: maintain a local SQLite FTS5 catalog of dataflows, datasets, dimensions, and a compact ~30-series staleness-tested seed so humans and LLMs can discover exact series without parsing megabytes of SDMX XML.
5. **Polite by construction**: one network boundary (`transport.py`) with TOML-pinned host allowlists, per-hop redirect validation, `16 MB` outbound streaming byte cap, in-process pacing, and a minimal in-memory circuit breaker.
6. **Public open-source quality**: Apache-2.0 licensed (chosen for explicit patent grant and alignment with BIS/SDMX ecosystem), offline-testable with recorded/synthetic fixtures, deterministic CI gates, and no proprietary dependencies.

### Non-Goals
- Real-time tick/intraday market data or paid vendor feeds (Bloomberg, Refinitiv, Haver).
- Standalone "Optional HTTP API" (redundant with Python SDK + CLI + MCP Streamable HTTP).
- Narrow FX-only/SOAP adapters (`nbp`, `cnb`, `bdi`, `bof`, `oenb`, `mnb`) or redundant/WAF-blocked Eurozone NCBs (`bdf`, `bportugal`, `bde`, `dnb`) — headline FX and policy rates for those countries are already covered via ECB and BIS.
- Forecasting, econometric modeling, or investment advice.

---

## 2. Prior Art & Empirical Prototype Findings (2026-11-30)

Prior-art queries run on **2026-11-30** across the official MCP Registry (`/v0/servers?search=ecb|central+bank|sdmx|bank+of+england|bundesbank|eurostat|dbnomics|riksbank|snb|bis`), GitHub (`gh search repos`), and PyPI:

### Existing MCP Servers
- **Official central bank MCPs**: None exist from ECB, BoE, Bundesbank, SNB, Riksbank, Norges Bank, or BIS.
- **Community MCPs**: `scka-de/ecb-mcp` (TS, MIT, ★4, dormant), `moureauf/boe-mcp` (TS, MIT, ★2, BoE-only), `malkreide/swiss-snb-mcp` (Python, MIT, ★0, SNB-only), `unicef-drp/sdmx-mcp` (Python, MIT, ★2, generic SDMX browser without non-SDMX banks or Python SDK), `Baffelan/sdmx-mcp-gateway` (Python, no license), `pipeworx-io/mcp-*` (JS, MIT, ★0, fragmented narrow packs), `AllRates-Today/central-bank-mcp` (TS, FX-only), `cyanheads/eurostat-mcp-server` (TS, Apache-2.0, ★11, Eurostat-only).
- **Conclusion**: No existing project provides a unified, library-first Python platform across European + UK central banks.

### Open-Source Data Libraries — Why We Own the SDMX Layer
- **`pysdmx`** (`bis-med-it/pysdmx`, Apache-2.0): Base install raises `ImportError: The 'data' extra is required` on CSV/XML parsing. `pysdmx[data,xml]` pulls in **`pandas` (11.4 MiB) + `pyarrow` (47.8 MiB) + `lxml` (5.0 MiB) + `sdmxschemas`** (~65+ MiB), violating our zero-bloat core goal.
- **`sdmx1`** (`khaeru/sdmx`, Apache-2.0): Requires `pandas`, `lxml`, and `requests`.
- **`OpenBB`** (`openbb-ecb`): Hardcodes a few ECB endpoints and pulls in `openbb-core`, `fastapi`, `pandas`, `beautifulsoup4`, `diskcache`.
- **`DBnomics`**: AGPL-3.0 Python client, third-party refresh lag, missing SNB/Riksbank/Norges Bank.

**Live SDMX dialect findings (2026-11-30):**
- Every SDMX hub emits a different CSV dialect (key column presence, delimiter, missing-value token, unit column, header names, and `updatedAfter` support).
- **`updatedAfter` is ECB-only**: Bundesbank (`3.4 MB`), BIS (`5.9 MB`), and Eurostat ignore or return full series on `updatedAfter`. On ECB, full single-series fetches with `detail=dataonly` are only `~410 KB` (vs `1.5–3.2 MB` with full attributes).
- **Decision:** Build an owned, dialect-profile-driven **SDMX-CSV + XML structure reader** (`sdmx_engine.py`, `defusedxml` + stdlib `csv`/`json`) and use **full-series atomic replace** in `v0.1.0` (dropping `updatedAfter` / `ACTION=Delete` / interval-stitching complexity).

---

## 3. Layered System Architecture

```text
+--------------------+      +------------------+      +------------------------+
|   Python SDK       |      |    CLI (cbdata)  |      |  MCP Server (FastMCP)  |
|  (direct import)   |      |  (scripts/export)|      |  (stdio / Streamable)  |
+---------+----------+      +--------+---------+      +-----------+------------+
          |                          |                            |
          +--------------------------+-------------+--------------+
                                                   |
                                                   v
                  +-------------------------------------------------------+
                  |        CentralBankService (synchronous core)          |
                  |  • Explicit Provider registry validated against TOML  |
                  |  • Exact-key get_series() + wildcard select()         |
                  |  • Sanitized SQLite FTS5 catalog search               |
                  |  • Full-series atomic replace SQLite WAL cache        |
                  +---------------------------+---------------------------+
                                              |
                         +--------------------+--------------------+
                         |                                         |
                         v                                         v
          +-------------------------------+       +--------------------------------+
          |  SDMX Dialect Engine          |       |    Native Provider Adapters    |
          |  (defusedxml + stdlib csv)    |       |  • BoE IADB CSV (Phase 2)      |
          |  • ECB (Phase 1)              |       |  • SNB Cube REST/CSV (Phase 3) |
          |  • BIS, BBK, NB, Eurostat,    |       |  • Riksbank SWEA + SWESTR (P3) |
          |    NBB (Phase 2 profiles)     |       |  • Danmarks Nationalbank (P3)  |
          +---------------+---------------+       +----------------+---------------+
                          |                                        |
                          +-------------------+--------------------+
                                              |
                                              v
                  +-------------------------------------------------------+
                  |  Network Transport Boundary (single httpx module)     |
                  |  • Static per-provider host allowlist (from TOML)     |
                  |  • Per-hop redirect host check                        |
                  |  • 16 MB outbound streaming response byte cap         |
                  |  • In-process pacing + minimal in-memory breaker      |
                  |  • BOM & charset normalization                        |
                  +-------------------------------------------------------+
```

---

## 4. Core Data Model

### 4.1 Exact-Key `SeriesID` vs Wildcard `select()`

Every canonical series identifier has the exact form:

```text
<provider>:<dataset>:<series_key>
```

Parsed with `series_id.split(":", 2)`.
- **`get_series(series_id, start=None, end=None, last_n=None, refresh=False) -> SeriesData`**: **Exact keys only.** Rejects wildcard segments (empty dot segments like `D..EUR` or trailing dots like `B.KPRA.SD.`) and `+` unions with `invalid_argument`.
- **`select(provider, dataset, key_pattern, ...) -> list[SeriesData]`**: Explicit multi-series wildcard query; reconstructs exact `SeriesID`s from response key columns (or DSD dimension ordering on keyless hubs like NB/BIS/Eurostat).

### 4.2 Normalized `Observation` & `SeriesData`

```python
@dataclass(frozen=True, slots=True)
class Observation:
    period: str                 # "2026-11-30", "2026-W47", "2026-10", "2026-Q3", "2026-S2", "2026"
    date: datetime.date         # Period end date (exact date for D/B) for uniform sorting
    value: float | None         # None for missing/suppressed ("", ".", "..", "NaN", "M")
    status: str | None = None   # SDMX OBS_STATUS / OBS_FLAG ("A", "P", "B", "E", "K", ...)

@dataclass(frozen=True, slots=True)
class SeriesData:
    series_id: str              # Exact "<provider>:<dataset>:<key>"
    provider: str               # "ecb", "boe", "bis", "bbk", ...
    dataset: str                # "FM", "IADB", "WS_CBPOL", ...
    key: str                    # Exact provider-native series key
    title: str                  # Human-readable series title (control/ANSI chars stripped)
    frequency: str              # "D", "B", "W", "M", "Q", "H", "A", "I" (irregular/event)
    unit: str | None            # "% per annum", "EUR", "Index", etc.
    unit_multiplier: int        # Power of 10 (0 = units, 6 = millions)
    source_url: str             # Canonical human-verifiable URL
    last_updated: str | None    # ISO 8601 timestamp if reported by provider
    fetched_at: str             # ISO 8601 UTC timestamp of retrieval
    attributes: dict[str, str]  # Extra provider metadata
    observations: tuple[Observation, ...]
```

**Date Normalization Contract (frequency-driven):**
- Daily/business (`D`/`B`): `YYYY-MM-DD`, BoE `DD Mon YYYY`, DK `YYYYMmmDdd` → `period="YYYY-MM-DD"`, exact `date`.
- Weekly (`W`): `YYYY-Www` → `period="YYYY-Www"`, `date=ISO week Sunday`.
- Monthly (`M`): `YYYY-MM` or BoE monthly `30 Jun 2026` → `period="YYYY-MM"`, `date=last_day_of_month`.
- Quarterly (`Q`): `YYYY-Q[1-4]` → `period="YYYY-Qn"`, `date=last_day_of_quarter`.
- Half-yearly (`H`): `YYYY-S[1-2]` → `period="YYYY-Sn"`, `date=Jun 30 / Dec 31`.
- Annual (`A`): `YYYY` → `period="YYYY"`, `date=Dec 31`.

### 4.3 Live-Verified Canonical Seed Series (ECB Phase 1 + Phase 2/3 Targets)

Every key below was verified live on **2026-11-30**:

| Concept | ECB (Phase 1) | Phase 2 / 3 Counterparts |
|---|---|---|
| Policy rate (daily in-force) | `ecb:FM:D.U2.EUR.4F.KR.DFR.LEV` (also `MRR_FR`, `MLFR`) | `boe:IADB:IUDBEDR`, `bis:WS_CBPOL:D.XM`, `nb:IR:B.KPRA.SD.R`, `snb:snbgwdzid:D0=LZ`, `riksbank:SWEA:SECBREPOEFF` |
| Overnight benchmark | `ecb:EST:B.EU000A2X2A25.WT` (€STR) | `boe:IADB:IUDSOIA` (SONIA), `snb:snbgwdzid:D0=SARON`, `riksbank:SWESTR:SWESTR` |
| EUR/USD FX | `ecb:EXR:D.USD.EUR.SP00.A` | `bbk:BBEX3:D.USD.EUR.BB.AC.000`, `boe:IADB:XUDLUSS` (USD/GBP), `nb:EXR:B.USD.NOK.SP` |
| 10Y sovereign yield | `ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y` | `boe:IADB:IUDMNPY`, `nb:GOVT_GENERIC_RATES:B.10Y.GBON`, `riksbank:SWEA:SEGVB10YC` |
| Headline inflation (YoY) | `ecb:HICP:M.U2.N.000000.4D0.ANR` *(replaced discontinued `ICP` Feb 2026)* | `estat:prc_hicp_minr:M.RCH_A.TOTAL.EA` |

---

## 5. SDMX Dialect Profiles, Cache & Catalog

### 5.1 Per-Provider SDMX Dialect TOML
Each SDMX provider declares its exact wire profile in `provider_definitions/<key>.toml`:
- `allowed_hosts`, `base_url`, `dataflow_path`, `dsd_path`, `data_path`
- `structure_format` (`xml21` in Phase 1; `json20` added in Phase 2 for BIS)
- `data_format_param` (`format=csvdata&detail=dataonly` on ECB; `format=sdmx_csv` on BBK; `format=csv` on NB/BIS; `format=SDMX-CSV` on Eurostat)
- `headers` (e.g., pinned `Accept-Language: en` on BBK so delimiter and titles are deterministic)
- `delimiter` (`,` or `;`), `has_key_col`, `column_map` (`key`, `period`, `value`, `status`, `unit`, `unit_mult`, `title`)
- `missing_tokens` (e.g., `["", "."]` on BBK)
- `lazy_catalog` (`true` for Eurostat's 7.08 MB / 8,167-dataflow catalog; `false` for ECB's 147 KB / 215 dataflows)
- `seed_series`: ~30 curated entries, each with explicit `max_age_days` (`D/B: 10`, `W: 21`, `M: 75`, `Q: 200`, `BIS: 14`).

### 5.2 SQLite WAL Full-Replace Cache & Sanitized FTS5
- **Connection invariants**: `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, short `BEGIN IMMEDIATE` write transactions.
- **Schema versioning**: `PRAGMA user_version` checked on open; any mismatch drops and rebuilds the disposable cache database cleanly (bundled seed lives read-only in package TOML, never mutated).
- **Full-series atomic replace**: On cache miss or TTL expiry (`D/B: 6h`, `W: 24h`, `M/Q/H/A: 72h`), fetch the full exact series with `detail=dataonly` and atomically replace all rows for `series_id` inside one transaction. Slice `start`/`end`/`last_n` locally from the complete cached series. This eliminates partial-window silent truncation, interior revision holes, and withdrawn-observation drift by construction.
- **Sanitized FTS5 search**: Raw FTS5 `MATCH` crashes on `/`, `-`, `:`, and boolean keywords (`EUR/USD`, `10-year yield`, `ecb:FM:...`, `NOT rate`). Search first checks exact/prefix `series_id` matches, then tokenizes and double-quotes every search term before querying FTS5.

---

## 6. CLI & MCP Surface Contracts

### 6.1 CLI (`cbdata`)
Subcommands: `providers`, `search`, `describe`, `fetch`, `sync-catalog`.
- **Exit codes**: `0` success, `2` invalid arguments/usage, `1` provider/network/cache error.
- **Streams**: structured data (`--format json|csv|table`) written strictly to `stdout`; diagnostics/warnings written to `stderr`.

### 6.2 MCP Server (`centralbank-data-mcp`, FastMCP 4)
All tools are **R0 read-only** (`readOnlyHint=True`, `destructiveHint=False`, `idempotentHint=True`), targeting MCP `2026-07-28` over stdio and stateless Streamable HTTP. See [docs/PERMISSIONS.md](PERMISSIONS.md) for the HTTP bearer & security boundary.

**Phase 1 Surface (5 tools — golden `tools/list` budget `< 12 KiB`):**
1. `cb_list_providers` — enabled central banks, protocol, catalog/cache state.
2. `cb_search_series` — sanitized FTS5 search across seed + synced dataflows (`limit` default 15, max 50).
3. `cb_describe_dataset` — dimensions & filtered allowed codes with stateless offset `next_cursor`.
4. `cb_get_series` — fetch 1–10 exact `series_id`s (`start`, `end`, `last_n` default `60`, `response_format="concise"|"detailed"`). Hard observation caps: **`500` total rows in `concise`**, **`2000` in `detailed`**, with explicit `truncated: true` + narrowing hint when cut.
5. `cb_status` — provider health, cache freshness, in-memory breaker state (`check=False` default).

*(Phase 2 adds a 6th tool: `cb_compare_indicators` with step/forward-fill alignment, explicit unit/direction metadata, shared deadline, and per-provider partial-failure status.)*

**MCP Rules:**
- Errors return `isError: true` with a closed JSON envelope (`code`, `retryable`, `retry_after_seconds`, `action`, `next_step`), `mask_error_details=True`, and **no `structuredContent`**.
- Open Pydantic output schemas (`extra="allow"`) paired with a concise text block; zero root-level JSON Schema combinators (`oneOf`/`anyOf`/`allOf`/`not`/`if`).
- JSONL structured logging to `stderr` (tool, outcome code, duration, hashed caller if present; never arguments, bodies, or keys).

---

## 7. Verification Contract

- **Offline CI gate (`ENFORCE_SKIP_LEDGER=1 make check`)**: `ruff check`, `ruff format --check`, `mypy --strict`, `pytest -m "not live"` with JUnit XML, `conftest.py` skip-reason ledger, and schema-1 `surface.json` + `tests/test_surface_coverage.py` ratchet (100% bound).
- **Zero-bloat wheel test**: Fresh venv installing the wheel with no extras imports `centralbank_data` and fetches via fake transport with zero `fastmcp`/`pandas`/`pyarrow`/`lxml` installed.
- **Property & mutant proofs (`Hypothesis` `ci` + `explore` profiles)**:
  - Cache slice property test comparing cached `get_series(start, end, last_n)` against the fake provider's full-series slice oracle across arbitrary query sequences.
  - FTS5 sanitizer fuzz test proving arbitrary Unicode/punctuation never raises `sqlite3.OperationalError`.
  - ≥2 fail-first `Mutant:` proofs recorded in commit messages.
- **Safety & MCP wire tests**: Static AST test pinning `httpx` imports to `transport.py`; golden `tools/list` snapshot + `< 12 KiB` budget; HTTP Host/Origin refusal, `1 MiB` inbound body cap, 32+ char bearer enforcement.
- **Recorded live & eval evidence**: `pytest -m live` staleness canary (per-series `max_age_days`) and 10-task fixture eval suite are recorded as release evidence on the milestone issue, not gating CI.

---

## 8. Phased Roadmap

Tracked via GitHub issues on `benjamin-di/centralbank-data`:
- **#1** Roadmap epic (10 high-signal providers)
- **#2** Phase 0 — Docs, `docs/PERMISSIONS.md`, and `pyproject.toml` alignment
- **#3** Phase 1 (`v0.1.0`) — Core SDK + SDMX 2.1 dialect engine + ECB + `cbdata` CLI + 5-tool MCP + Jenkins CI
- **#4** Phase 2 (`v0.2.0`) — BoE IADB + 5 SDMX profiles (BIS, BBK, NB, Eurostat, NBB) + `cb_compare_indicators`
- **#5** Phase 3 (`v0.3.0`) — Non-Eurozone sovereigns (SNB, Sveriges Riksbank, Danmarks Nationalbank)
