# Changelog

All notable changes to `centralbank-data` will be documented in this file.

## [0.15.1] - 2026-12-27

### Fixed

- Keep non-performing loan ratios independent of page size. Each loan group uses only its own performing and non-performing balances, even when the other status falls outside the page. Incomplete or invalid pairs have no ratio.

### Upgrade

- Action required: none.
- Rollback: Compatible with 0.15.0. Reverting can show incorrect ratios on truncated pages.

## [0.15.0] - 2026-12-26

### Changed

- Reproduce the ECB and Bank of England comparison in the quick start. The notebook checks for incomplete comparisons before plotting (90ed34e).

### Added

- Launch the optional MCP server by package name in clients that support MCP Registry runtime arguments. The core Python install stays lightweight (90ed34e).

### Upgrade

- Action required: none.
- Rollback: compatible with 0.14.1. The new registry command requires 0.15.0 or later.

## [0.14.1] - 2026-12-26

### Fixed

- Read cached comparison points in one SQLite snapshot across countries. Missing and expired series are fetched after the snapshot closes (a27d4bd).

### Upgrade

- Action required: none.
- Rollback: compatible with 0.14.0.

## [0.14.0] - 2026-12-26

### Added

- Check comparison status and alternate sources in the SDK, CLI JSON and MCP results (231e5d2).
- During outages, use BIS bulk data for curated policy rates, inflation, housing and credit, and Danmarks Nationalbank's change dates for its two official rates. These sources never overwrite cached daily history. The 37 BIS exchange rates still require SDMX or a cached response (231e5d2).

### Fixed

- A comparison with no successful retrievals now exits 1 in the CLI and returns an MCP tool error. The CLI retains the rows. Partial comparisons still succeed (231e5d2).
- Report refused maintenance redirects as provider outages and retain cached values with the stale flag (231e5d2).
- Use annual IMF Labour Force Statistics for Bhutan unemployment. The historical World Economic Outlook series remains accessible by its original ID (231e5d2).

### Upgrade

- Action required: none.
- Rollback: compatible with 0.13.4.

## [0.13.4] - 2026-12-26

### Changed

- Reproduce the 2025 ECB and Bank of England rate comparison in a notebook with saved results and a Colab link (fbf0731).
- Run the optional MCP server with uvx or a local installation (fbf0731).

### Upgrade

- Action required: none.
- Rollback: compatible with 0.13.3.

## [0.13.3] - 2026-12-26

### Fixed

- Correct UK and US coverage and clarify that country availability depends on the indicator (7292643).
- Link package documentation to the quick start with working Python, CLI and MCP examples (7292643).

### Upgrade

- Action required: none.
- Rollback: compatible with 0.13.2.

## [0.13.2] - 2026-12-26

### Changed

- Supervisory bank data sync now downloads and verifies files before opening a database write transaction, committing one exercise at a time so concurrent reads stay unblocked and partial failures preserve earlier exercises.
- Streaming file downloads share retry and per-provider timeout handling with regular requests.
- Provider capability flags (multi-country search, paginated schema, conditional 304 caching, and batch revalidation) are now defined in provider TOML definitions and cached on load, surfacing IMF and OECD datasets for country-qualified searches and enabling conditional 304 caching for Banco de Portugal and BEA.
- Supervisory fact queries and MCP HTTP server setup are split into dedicated modules, and CLI `--breakdown` choices are derived from `BreakdownPreset`.

### Upgrade

- Action required: none.
- Rollback: compatible with 0.13.1.

## [0.13.1] - 2026-12-23

### Fixed

- The MCP server's background refresh asks for at most 50 series at a time, and the container limits the allocator's memory pools. Refreshing 281 IMF series at once took about 250 MB; the peak is now less than half.

### Upgrade

- Action required: none.
- Rollback: compatible with 0.13.0.

## [0.13.0] - 2026-12-23

### Changed

- "Core CPI" for the US finds the core CPI index instead of nothing. The OECD has no yearly rate after August 2026, because the October 2025 survey never took place.
- An employment rate is told apart from the number of people in work.

### Added

- US core CPI (index and monthly change), headline CPI index, housing starts, hourly earnings, manufacturing wage growth and employment, all from the OECD and without a key.
- Industrial and manufacturing production growth, CPI on the previous month, employment, wage growth and housing starts for up to 12 more countries outside the Eurostat area, including Japan, Canada, South Korea, India and the UK.
- Short names `EARNINGS` and `ACTIVITY` for the OECD datasets on hourly earnings and on production, sales and dwellings started.

### Upgrade

- Action required: none.
- Rollback: compatible with 0.12.0; the new series are then not found by search.

## [0.12.0] - 2026-12-23

### Changed

- The US 10-year yield in comparisons comes from the Federal Reserve.
- Search matches the number and unit of a tenor together, so 3 years no longer finds a 3-month series, and country names only as a whole, so Niger no longer finds Nigeria.
- Search keeps core CPI and core PCE apart, the size of an economy and its growth, and a trade deficit and a budget deficit. It reports "not seasonally adjusted" when a series does not offer it.
- A bare "rate" of a country or its central bank means the policy rate.

### Added

- International Monetary Fund (`imf`): inflation, growth, unemployment, trade and current account balances, government debt and budget balance, foreign exchange reserves, exchange rates and policy rates for countries no other provider here covers, plus GDP in US dollars and per person. Any other IMF series works by its ID. Projections are left out.
- US Federal Reserve (`fed`): Treasury yields from 1 month to 30 years and the M1 and M2 money stock.
- US Bureau of Economic Analysis (`bea`): PCE and core PCE inflation, real consumer spending, the saving rate and annualised GDP growth, plus every other national accounts series by its code.
- `compare_indicators` covers about 150 countries for inflation and 160 for growth and government debt. Annual IMF figures are marked as annual.
- The command line prints units in words. Its JSON adds `unit_label` and `attributes`, and comparisons add `history` when older values are missing for now.

### Fixed

- A shortened answer no longer replaces newer stored values or leaves an unmarked gap in the history.
- Asking for dates before a shortened history is an error instead of an empty answer.
- A comparison of many countries is requested in batches of at most 60, which stay below the size limit.

### Upgrade

- Action required: none.
- Rollback: compatible with 0.11.0; series from the three new providers are then unknown.

## [0.11.0] - 2026-12-22

### Changed
- UK inflation comes from the Office for National Statistics, about a month earlier than before. US, Canadian, Korean and Brazilian inflation come from the OECD, one to two months earlier, with identical values.
- UK M4 is stated in millions of pounds. It was reported as pounds.
- The two Bank of England exchange rates are titled GBP/USD and GBP/EUR, which is what their values are.
- The background refresher asks for all countries of a dataset at once, and waits an hour when a publisher says it is asked too often.

### Added
- The UK Office for National Statistics (`ons`): 42 curated series, any other of its 58,000 by code, and a live search of its datasets.
- The OECD (`oecd`): inflation, core and food inflation, unemployment, GDP, 10-year yields, interbank rates, retail sales, trade, current account, money, share prices and consumer confidence, for the countries that are up to date.
- Eurostat quarterly GDP growth, government debt and budget balance, retail sales, wages, producer prices, industrial production and youth unemployment; ECB food inflation; BIS government, household and private debt and 37 rates against the US dollar.
- A test asks 41 subjects for 26 countries and allows only the right series or a note about what is missing.
- Comparisons `core_cpi_yoy` and `government_debt`. The other comparisons gain the UK, the US, Japan, Canada and more.
- `unit_label` says the unit and its scale in words, such as "million pounds sterling".
- `attributes.period_note` says which months a three-month average covers.

### Fixed
- A currency pair quoted the other way round from the question says so in `not_covered`.
- Words that only give context in a title ("% of GDP", "US dollars", "excluding tobacco") no longer decide a search.
- BIS datasets published above version 1.0, such as `WS_TC`, can be reached.

### Upgrade
- Action required: none.
- Rollback: compatible with 0.10.0 and 0.9.1.

## [0.10.0] - 2026-12-22

### Added
- Indicator comparisons list requested countries and providers without a series in `not_covered`, instead of leaving them out silently.
- `UK` and `EL` are accepted as country codes for the United Kingdom and Greece in comparisons.

### Upgrade
- Action required: none.
- Rollback: compatible with 0.9.1, 0.9.0 and 0.8.1.

## [0.9.1] - 2026-12-22

### Changed
- The container image is built and smoke-tested in the release run and published only if it passes.

### Fixed
- Two-letter codes that are also English words (AT, BE, IN, IS, IT, MY, NO) are used as a country only where that is clear and are otherwise listed in `not_covered`. "WHAT IS GDP?" no longer means Iceland, and "IT GDP VS DE GDP" covers both countries.
- "Inflation excluding food" and "inflation excluding energy" say that core inflation, which leaves out both, is not exactly what was asked for.
- A response with an unreadable unit multiplier is refused instead of being read as "no multiplier".

### Upgrade
- Action required: none.
- Rollback: compatible with 0.9.0 and 0.8.1.

## [0.9.0] - 2026-12-22

### Changed
- A failed batch returns cached copies at once instead of repeating the request for every country, gateway errors are retried once, and slow publishers get longer.
- Denmark's policy rate is now the certificates of deposit rate. Recent values return at once; full history loads in the background.
- The Swiss 10-year yield comes from the table that replaced the one the SNB stopped updating in July 2025.
- The background refresher keeps every indicator country and expired catalog up to date.
- The container image installs exactly the dependencies in `uv.lock`.

### Added
- Data age on every result: `latest_period`, `latest_value`, `age_days`, and `freshness` (`current`, `overdue`, or `inactive`). A table its publisher abandoned is no longer presented as today's value.
- Plain-English search with synonyms, country names, tenors, and currency pairs. Each hit lists the parts of the question it does not cover (`not_covered`), and a question about one country is never answered with another.
- Indicators `unemployment_rate`, `gdp_yoy`, and `house_prices_yoy`, and more than 400 curated series, including policy rates for 34 economies and inflation for 58.
- `CentralBankService.get_many()` for batched requests, `cbdata compare --countries` and `--compare-to`, and a daily live check of every curated series.

### Fixed
- EBA units: capital amounts were labelled as ratios, and ratios as EUR millions or unknown. Data that is already stored is corrected too.
- A locked cache is no longer mistaken for a damaged one and deleted, and processes can create one together.
- `select()` returned nothing for BIS, Eurostat, Norges Bank, and the National Bank of Belgium.
- An unknown bank or metric is an error with suggestions instead of an empty result, and bank names match whatever legal form is typed.
- An incomplete series key is refused instead of mixing several series.

### Upgrade
- Action required: none for the server or the CLI. Python callers replace `prefetch_sdmx_unions()` with `get_many()` and expect a `not_found` error for an unknown bank or metric.
- Rollback: compatible with 0.8.1, which reads the same cache files.

## [0.8.1] - 2026-12-01

### Added
- `sort_by="amount_desc"` for bank-level facts, and dataset, breakdown, and size telemetry.

### Changed
- Supervisory queries use SQLite statistics, and per-request access logs are off.

## [0.8.0] - 2026-12-01

### Added
- Background supervisory sync for the HTTP server (`CBDATA_SUPERVISORY_AUTO_SYNC`, `CBDATA_SUPERVISORY_GRANULAR`).
- Bank-level supervisory data: EBA Transparency Exercise, EBA Stress Test, and ECB SSM Stress Test, with granular breakdowns, `cbdata banks`, and three MCP tools.

### Fixed
- Supervisory sync commits inside a WAL transaction, so readers never see a half-loaded release.

## [0.7.0] - 2026-12-01

### Added
- `countries` filter for comparisons, `include_latest` for search, and a background revalidator for the HTTP server.
- ECB Supervisory Banking Statistics headline ratios.

## [0.6.0] - 2026-11-30

### Added
- Per-call telemetry, ETag revalidation, per-host pacing, and batched SDMX requests.

## [0.5.1] - 2026-11-30

### Added
- Cyprus headline series.

## [0.5.0] - 2026-11-30

### Added
- `compare_to` changes in comparisons, a dataset schema cache, and headline series for Poland, Czech Republic, Hungary, Romania, Iceland, France, Netherlands, and Austria.

### Changed
- Multi-series requests run in parallel.

## [0.4.1] - 2026-11-30

### Added
- Italy, Ireland, and Greece headline series.

## [0.4.0] - 2026-11-30

### Added
- Banco de Portugal and Banco de España.

## [0.3.2] - 2026-11-30

### Fixed
- Dataset descriptions for BIS, Eurostat, and the National Bank of Belgium, and bounded fallbacks for oversized responses.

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
