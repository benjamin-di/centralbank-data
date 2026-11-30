# European & UK Central Bank Data Warehouses

Technical reference for every central bank data warehouse (plus BIS and Eurostat) targeted by `centralbank-data`. Live endpoint checks were verified on **2026-11-30**.

---

## Protocol Taxonomy

Every European and UK central bank falls into one of five technical integration families:

| Family | Protocol / Format | Institutions | Implementation Effort |
|---|---|---|---|
| **1. SDMX 2.1 / 3.0 REST** | Standardized SDMX REST (`sdmx-json`, `csvdata`, XML structures) | **ECB (+ ESRB)**, **Bundesbank**, **Norges Bank**, **NBB**, **BIS**, **Eurostat** | **One shared engine** (`pysdmx`) + per-bank TOML config |
| **2. Modern Custom REST / Cube** | JSON metadata + JSON/CSV data | **SNB**, **Sveriges Riksbank**, **Banco de Portugal**, **NBP**, **CNB**, **Banco de España**, **Banca d'Italia**, **DNB** | Small dedicated adapter (~100–200 LOC each) |
| **3. Opendatasoft Explore API** | ODS v2.1 REST + ODSQL | **Banque de France (Webstat)** | Dedicated ODS v2.1 adapter |
| **4. PxWeb / StatBank REST** | Nordic JSON-stat / PxWeb v1 | **Danmarks Nationalbank**, **Bank of Finland** | Shared PxWeb adapter |
| **5. Legacy CSV / XML / SOAP** | Query-string CSV, custom XML, or SOAP | **Bank of England (IADB)**, **OeNB**, **MNB** | Dedicated adapter + curated catalog |

---

## Tier 1 — Primary Targets (Supra-national & UK)

### 1. European Central Bank (ECB) — *including ESRB*
- **Warehouse:** ECB Data Portal (successor to the Statistical Data Warehouse / SDW)
- **Docs:** <https://data.ecb.europa.eu/help/api/overview> · Data Portal: <https://data.ecb.europa.eu/>
- **Protocol:** SDMX 2.1 REST
- **Base URL:** `https://data-api.ecb.europa.eu/service/`
- **Auth:** None (free, keyless)
- **Live-verified endpoints:**
  - Dataflows: `GET /service/dataflow/ECB?detail=allstubs` (`Accept: application/xml` → `200 OK`)
  - Observations (JSON): `GET /service/data/EXR/D.USD.EUR.SP00.A?lastNObservations=1&format=jsondata` (`200 OK`)
  - Observations (CSV): `GET /service/data/EXR/D.USD.EUR.SP00.A?lastNObservations=1&format=csvdata` (`200 OK`)
- **Discovery:** Full SDMX 2.1 structural metadata (`dataflow`, `datastructure`, `codelist`, `conceptscheme`). Agency IDs include `ECB` and `ESRB` (European Systemic Risk Board).
- **Key datasets (dataflows):**
  - `FM` — Financial Markets (policy rates: DFR, MRO, MLF; EURIBOR)
  - `EST` — Euro Short-Term Rate (€STR)
  - `EXR` — Euro foreign exchange reference rates
  - `YC` — Euro area AAA & all-issuer sovereign yield curves (spot, forward, par)
  - `ICP` — Harmonised Index of Consumer Prices (HICP)
  - `BSI` — Balance Sheet Items (M1, M2, M3, MFI loans/deposits)
  - `MIR` — MFI Interest Rate Statistics (household mortgage & corporate lending rates)
  - `BLS` — Euro area Bank Lending Survey
  - `MNA` / `QSA` — National & Sector Accounts (GDP, household saving)
  - `CBD2` / `SUP` — Consolidated Banking Data & Supervisory Banking Statistics
  - `ILM` — Internal Liquidity Management (Eurosystem balance sheet, excess liquidity)
- **Quirks & Notes:**
  - `dataflow` returns XML (`application/vnd.sdmx.structure+xml`) — requesting `structure+json` returns `406 Not Acceptable`.
  - Supports `startPeriod`, `endPeriod`, `lastNObservations`, `firstNObservations`, `updatedAfter` (ISO 8601), `detail=dataonly|serieskeysonly|nodata`.
  - Wildcards in series keys are empty segments (e.g. `D..EUR.SP00.A` for all currencies).
  - High reliability; polite pacing recommended (no published hard quota, but avoid concurrent bulk downloads).
- **Target Phase:** **Phase 1 (MVP)**

### 2. Bank of England (BoE)
- **Warehouse:** Statistical Interactive Database (IADB)
- **Docs:** <https://www.bankofengland.co.uk/boeapps/database/help.asp> · Portal: <https://www.bankofengland.co.uk/boeapps/database/>
- **Protocol:** HTTP query-string CSV / XML (not SDMX)
- **Base URL:** `https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp`
- **Auth:** None (free, keyless)
- **Live-verified endpoint:**
  - `GET /_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=01/Jan/2026&Dateto=10/Jan/2026&SeriesCodes=IUDBEDR&CSVF=TN&UsingCodes=Y&VPD=Y&VFD=N` (`200 OK`, `application/csv`, returns `DATE,IUDBEDR`)
- **Discovery:** **No native catalog or search API.** Series codes are 7-character alphanumeric strings (e.g., `IUDBEDR` = Bank Rate, `IUDSOIA` = SONIA, `IUDMNPY` = 10Y gilt par yield, `XUDLUSS` = GBP/USD spot, `LPMAUYN` = M4). `centralbank-data` will ship a curated BoE catalog + optional HTML metadata indexer for series descriptions/units.
- **Quirks & Notes:**
  - Requires a non-empty `User-Agent` header (bare bot requests can be blocked/throttled).
  - Date parameters use `DD/Mon/YYYY` (`01/Jan/2026`); CSV dates return in `DD Mon YYYY` format (must normalize to ISO `YYYY-MM-DD`).
  - `CSVF=TN` (tabular, no titles) vs `CSVF=TT` (tabular with titles) vs `CSVF=CN` (columnar).
  - Missing/holiday observations may appear as empty strings or `..`.
  - Multiple series can be batched in one request via comma-separated `SeriesCodes`.
- **Target Phase:** **Phase 2**

---

## Tier 2 — Major Eurozone National Central Banks (NCBs)

### 3. Deutsche Bundesbank (Germany)
- **Warehouse:** Bundesbank Time Series Database
- **Docs:** <https://www.bundesbank.de/en/statistics/time-series-databases/help-for-sdmx-web-service>
- **Protocol:** SDMX 2.1 REST
- **Base URL:** `https://api.statistiken.bundesbank.de/rest/`
- **Auth:** None
- **Live-verified endpoints:**
  - Dataflows: `GET /rest/metadata/dataflow/BBK` (`Accept: application/xml` → `200 OK`)
  - Observations (CSV): `GET /rest/data/BBEX3/D.USD.EUR.BB.AC.000?lastNObservations=1&format=csv` (`200 OK`)
- **Key datasets:** `BBEX3` (FX), `BBSIS` (Svensson Bund yield curves), `BBK01` (classic Bundesbank macro/money/banking), `BBFB1` (balance sheets), `BBDE1` (macro indicators).
- **Quirks & Notes:**
  - Metadata lives under `/rest/metadata/...` (note the extra `/metadata/` segment compared to ECB's `/service/dataflow/...`).
  - CSV responses use semicolon (`;`) delimiter and UTF-8 BOM, with paired `*_FLAGS` columns.
  - Agency ID: `BBK`.
- **Target Phase:** **Phase 2** (shared SDMX engine)

### 4. Banque de France (France)
- **Warehouse:** Webstat
- **Docs:** <https://webstat.banque-france.fr/api/explore/v2.1/console> · Portal: <https://webstat.banque-france.fr/>
- **Protocol:** Opendatasoft Explore API v2.1 (JSON, CSV, Parquet)
- **Base URL:** `https://webstat.banque-france.fr/api/explore/v2.1/`
- **Auth:** None for public access (optional free API key for higher rate limits)
- **Live-verified endpoint:**
  - Catalog: `GET /api/explore/v2.1/catalog/datasets?limit=1` (`200 OK`, `42,804` datasets indexed)
- **Discovery:** First-class built-in full-text search (`/catalog/datasets?where=...`) and SQL-like ODSQL filtering (`/catalog/datasets/{dataset_id}/records`).
- **Quirks & Notes:** Supports native Parquet export on large datasets; rate limits are generous for authenticated keys and modest for anonymous calls.
- **Target Phase:** **Phase 3A**

### 5. Banca d'Italia (Italy)
- **Warehouse:** Base Dati Statistica (BDS) / Infostat + Exchange Rates Portal
- **Docs:** <https://infostat.bancaditalia.it/> · FX API: <https://tassidicambio.bancaditalia.it/terzevalute-wf-web/>
- **Protocol:** REST JSON/CSV (FX) + BDS Infostat web services
- **Auth:** None
- **Quirks & Notes:** Legacy `a2a.bancaditalia.it` SDMX paths have migrated/changed; BDS v2 endpoints and the dedicated FX API (`tassidicambio.bancaditalia.it`) require verifying exact current REST routes during Phase 3B implementation.
- **Target Phase:** **Phase 3B**

### 6. Banco de España (Spain)
- **Warehouse:** BIEST (Banco de España Statistical Information System)
- **Docs:** <https://www.bde.es/wbe/en/estadisticas/>
- **Protocol:** REST JSON (`bierest`) + downloadable bulk CSV/Excel files
- **Base URL:** `https://app.bde.es/bierest/resources/srdatosapp/`
- **Auth:** None
- **Quirks & Notes:** Returns `HTTP 412 Precondition Failed` on bare/default bot headers; requires standard HTTP client headers (`Accept`, `Accept-Language`, browser-compatible `User-Agent`).
- **Target Phase:** **Phase 3B**

### 7. Banco de Portugal (Portugal)
- **Warehouse:** BPstat
- **Docs:** <https://bpstat.bportugal.pt/data/docs> · Portal: <https://bpstat.bportugal.pt/>
- **Protocol:** REST JSON (JSON-stat 2.0 for observations, REST JSON for domains/dimensions)
- **Base URL:** `https://bpstat.bportugal.pt/data/v1/`
- **Auth:** None
- **Live-verified endpoint:**
  - Domains: `GET /data/v1/domains/?lang=EN` (`200 OK`)
- **Discovery:** Clean hierarchical REST (`/domains/`, `/domains/{id}/datasets/`, `/datasets/{id}/`, `/series/`).
- **Target Phase:** **Phase 3A**

### 8. Oesterreichische Nationalbank (Austria — OeNB)
- **Warehouse:** ISAweb
- **Docs:** <https://www.oenb.at/en/Statistics/User-Defined-Tables/webservice.html>
- **Protocol:** REST XML / CSV
- **Base URL:** `https://www.oenb.at/isadataservice/`
- **Auth:** None
- **Live-verified endpoint:**
  - `GET /isadataservice/content?lang=EN&report=1.1` (`200 OK`, XML)
- **Quirks & Notes:** Organized by numeric report IDs and position codes (`report=1.1`, `pos=...`).
- **Target Phase:** **Phase 3B**

### 9. National Bank of Belgium (NBB)
- **Warehouse:** NBB.Stat
- **Docs:** <https://stat.nbb.be/>
- **Protocol:** SDMX / OECD `.Stat` (`sdmx-json`)
- **Base URL:** `https://stat.nbb.be/sdmx-json/`
- **Auth:** None
- **Quirks & Notes:** Strict TLS/WAF filtering on automated clients (bare requests can trigger connection reset); verify HTTP/2 + standard headers during implementation.
- **Target Phase:** **Phase 3B**

### 10. De Nederlandsche Bank (Netherlands — DNB)
- **Warehouse:** DNB Data Search / Open Data API
- **Docs:** <https://www.dnb.nl/en/statistics/data-search/> · Developer Portal: <https://developer.dnb.nl/>
- **Protocol:** REST JSON (Azure API Management) + bulk CSV downloads
- **Auth:** Free API key required for APIM endpoints; bulk CSV tables are open.
- **Quirks & Notes:** Because it requires an optional free API key, DNB will be gated behind `DNB_API_KEY` (gracefully reported as `not_configured` when unset).
- **Target Phase:** **Phase 3B**

### 11. Bank of Finland (Suomen Pankki)
- **Warehouse:** Bank of Finland Open Data / StatFin PxWeb
- **Docs:** <https://www.suomenpankki.fi/en/statistics/>
- **Protocol:** PxWeb JSON-stat v1 (shared Nordic standard with Statistics Finland `pxdata.stat.fi`)
- **Auth:** None
- **Target Phase:** **Phase 3B**

---

## Tier 3 — Non-Eurozone European Central Banks

### 12. Swiss National Bank (SNB)
- **Warehouse:** SNB Data Portal
- **Docs:** <https://data.snb.ch/en/help> · Portal: <https://data.snb.ch/>
- **Protocol:** REST Cube API (JSON metadata + CSV/XLSX observations)
- **Base URL:** `https://data.snb.ch/api/cube/{cubeId}/`
- **Auth:** None
- **Live-verified endpoints:**
  - Dimensions: `GET /api/cube/snbgwdzid/dimensions/en` (`200 OK`, JSON)
  - Data (CSV): `GET /api/cube/snbgwdzid/data/csv/en?fromDate=2026-01` (`200 OK`, semicolon-delimited CSV with `CubeId`/`PublishingDate` preamble)
- **Key cubes:** `snbgwdzid` (SNB policy rate), `snbzrepo` (SARON / money market), `devkum` (FX rates), `rendoblim` (Swiss Confederation bond yields), `snbbipo` (SNB balance sheet), `snboffzisa` (official rates).
- **Quirks & Notes:** CSV files include 2–3 header metadata lines before the column header row and use `;` as delimiter with UTF-8 BOM. Very clean and fast.
- **Target Phase:** **Phase 3A**

### 13. Sveriges Riksbank (Sweden)
- **Warehouse:** SWEA (Interest & Exchange Rates) + Macro APIs
- **Docs:** <https://developer.api.riksbank.se/>
- **Protocol:** REST JSON (OpenAPI 3.0)
- **Base URL:** `https://api.riksbank.se/swea/v1/`
- **Auth:** None for basic access (optional free subscription key via `Ocp-Apim-Subscription-Key` for higher rate limits)
- **Live-verified endpoint:**
  - Series list: `GET /swea/v1/Series` (`200 OK`, JSON array of all series with IDs and descriptions)
- **Key series:** `SECBREPOEFF` (policy rate), `SWESTR` (overnight rate), `SEKUSDPMI` / `SEKEURPMI` (FX), `SEGVB10Y` (10Y government bond).
- **Quirks & Notes:** Cleanest non-SDMX REST API in Europe. Free tier is rate-limited (~5 req/min anonymous; much higher with free key).
- **Target Phase:** **Phase 3A**

### 14. Norges Bank (Norway)
- **Warehouse:** Norges Bank Data API
- **Docs:** <https://www.norges-bank.no/en/topics/Statistics/open-data/>
- **Protocol:** SDMX 2.1 REST (`sdmx-json`, CSV, XML)
- **Base URL:** `https://data.norges-bank.no/api/`
- **Auth:** None
- **Live-verified endpoint:**
  - `GET /api/data/EXR/B.USD.NOK.SP?format=sdmx-json&lastNObservations=1` (`200 OK`)
- **Key datasets:** `EXR` (exchange rates), `IR` (policy rate, NOWA, government bond yields), `GOVT_GENERIC_RATES`, `CLI` (composite leading indicators).
- **Quirks & Notes:** Clean SDMX 2.1; directly supported by our shared SDMX engine.
- **Target Phase:** **Phase 2** (shared SDMX engine)

### 15. Danmarks Nationalbank (Denmark)
- **Warehouse:** Nationalbanken StatBank (`nationalbanken.statbank.dk`)
- **Docs:** <https://www.dst.dk/en/Statistik/brug-statistikken/muligheder-i-statistikbanken/api>
- **Protocol:** StatBank / PxWeb REST v1 (JSON, CSV)
- **Base URL:** `https://api.statbank.dk/v1/` (and `https://nationalbanken.statbank.dk/api/v1/`)
- **Auth:** None
- **Live-verified endpoint:**
  - `GET https://api.statbank.dk/v1/tables?lang=en&format=JSON` (`200 OK`)
- **Discovery:** `/subjects`, `/tables`, `/tableinfo/{id}`, `/data/{id}/CSV`.
- **Target Phase:** **Phase 3A**

### 16. Narodowy Bank Polski (Poland — NBP)
- **Warehouse:** NBP Web API
- **Docs:** <https://api.nbp.pl/en.html>
- **Protocol:** REST JSON / XML
- **Base URL:** `https://api.nbp.pl/api/`
- **Auth:** None
- **Live-verified endpoint:**
  - `GET /api/exchangerates/tables/A/?format=json` (`200 OK`)
- **Quirks & Notes:** Covers FX tables (A, B, C) and gold prices with a max 367-day window per request (adapter must chunk longer date ranges). Broader Polish monetary/policy-rate stats are published as downloadable tables or via BIS/Eurostat.
- **Target Phase:** **Phase 3B**

### 17. Czech National Bank (Czechia — CNB)
- **Warehouse:** CNB Open Data API (FX/rates) + ARAD Time Series System
- **Docs:** <https://api.cnb.cz/cnbapi/swagger-ui.html> · ARAD: <https://www.cnb.cz/arad/>
- **Protocol:** REST JSON (OpenAPI)
- **Base URL:** `https://api.cnb.cz/cnbapi/`
- **Auth:** None
- **Live-verified endpoint:**
  - `GET /cnbapi/exrates/daily` (`200 OK`, JSON)
- **Key endpoints:** `/exrates/daily`, `/cnbapi/pribor/daily`, `/cnbapi/skd/...`.
- **Target Phase:** **Phase 3B**

### 18. Magyar Nemzeti Bank (Hungary — MNB)
- **Warehouse:** MNB Exchange Rate Web Service + Statistical Time Series
- **Docs:** <https://www.mnb.hu/en/arfolyam-lekerdezes>
- **Protocol:** SOAP/XML (for FX) + downloadable Excel/CSV tables (for macro/rates)
- **Base URL:** `https://www.mnb.hu/arfolyamok.asmx`
- **Auth:** None
- **Live-verified endpoint:** `GET /arfolyamok.asmx?WSDL` (`200 OK`)
- **Target Phase:** **Phase 3B** (low priority; BIS already provides Hungary's policy rate and key macro series via SDMX)

---

## Adjacent European & Global Hubs (Shared SDMX Engine)

### 19. Bank for International Settlements (BIS)
- **Warehouse:** BIS Data Portal
- **Docs:** <https://stats.bis.org/api-doc/v2/>
- **Protocol:** SDMX 2.1 / v2 REST (`sdmx-json`, CSV, XML)
- **Base URL:** `https://stats.bis.org/api/v2/`
- **Auth:** None
- **Live-verified endpoints:**
  - Dataflows: `GET /api/v2/structure/dataflow/BIS?detail=allstubs` (`200 OK`, JSON)
  - Observations: `GET /api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D.XM?lastNObservations=1&format=csv` (`200 OK`)
- **Why include:** Gives unified, cross-country series for **all** European & UK central banks in one schema: `WS_CBPOL` (central bank policy rates), `WS_LONG_CPI` (long-run CPI), `WS_SPP` (property prices), `WS_TC` (total credit), `WS_EER` (effective exchange rates), `WS_LBS_D_PUB` (locational banking statistics).
- **Target Phase:** **Phase 2** (shared SDMX engine)

### 20. Eurostat
- **Warehouse:** Eurostat Dissemination Database
- **Docs:** <https://wikis.ec.europa.eu/display/EUROSTATHELP/API+-+Getting+started+with+statistics+API>
- **Protocol:** SDMX 2.1 & 3.0 REST (JSON-stat 2.0, SDMX-XML, CSV)
- **Base URL:** `https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/` (and `/3.0/`)
- **Auth:** None
- **Live-verified endpoint:**
  - `GET /sdmx/2.1/data/prc_hicp_manr/M.RCH_A.CP00.EA?lastNObservations=1&format=JSON` (`200 OK`)
- **Why include:** Official EU GDP, HICP, unemployment, and government debt/deficit — almost always analyzed alongside ECB monetary and banking series.
- **Target Phase:** **Phase 2** (shared SDMX engine)
