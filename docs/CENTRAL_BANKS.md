# European & UK Central Bank Data Warehouses

Live-verified technical reference for all 20 central bank / European statistical data warehouses evaluated for `centralbank-data`. Every endpoint, HTTP status, payload size, and quirk below was tested directly on **2026-11-30**.

---

## Protocol Taxonomy

| Family | Protocol / Format | Institutions | Implementation Effort |
|---|---|---|---|
| **1. SDMX 2.1 / 3.0 REST** | Standardized SDMX REST (`csvdata`/`SDMX-CSV` + XML/JSON structures) | **ECB**, **Bundesbank**, **Norges Bank**, **BIS**, **Eurostat** | **One shared zero-dep engine** (`defusedxml` + stdlib `csv`/`json`) + per-bank TOML |
| **2. Modern Custom REST / Cube** | JSON metadata + JSON/CSV data | **SNB**, **Sveriges Riksbank**, **Banco de Portugal**, **NBP**, **CNB**, **Banca d'Italia (FX)**, **Bank of Finland (FX)** | Small dedicated adapter (~100–200 LOC each) |
| **3. Opendatasoft Explore API** | ODS v2.1 REST + ODSQL | **Banque de France (Webstat)** | Dedicated ODS v2.1 adapter (remote search) |
| **4. StatBank / PxWeb REST** | Nordic StatBank v1 JSON/CSV | **Danmarks Nationalbank** (`DN*` tables on `api.statbank.dk`) | Dedicated StatBank v1 adapter |
| **5. Legacy CSV / XML / SOAP** | Query-string CSV, custom XML, or SOAP | **Bank of England (IADB)**, **OeNB**, **MNB** | Dedicated adapter + curated catalog |
| **6. Blocked / Deferred** | WAF-blocked or undocumented catalog | **NBB**, **DNB**, **Banco de España** | Documented below; macro series covered via ECB/BIS |

---

## Tier 1 — Primary Targets (Supra-national & UK)

### 1. European Central Bank (ECB)
- **Warehouse:** ECB Data Portal (ex-SDW)
- **Docs:** <https://data.ecb.europa.eu/help/api/overview> · Portal: <https://data.ecb.europa.eu/>
- **Protocol:** SDMX 2.1 REST
- **Base URL:** `https://data-api.ecb.europa.eu/service/`
- **Auth:** None (free, keyless)
- **Live-verified endpoints (2026-11-30):**
  - Dataflows (all hosted agencies): `GET /service/dataflow/all?detail=allstubs` (`Accept: application/xml`) → **`200 OK`**, `78,585 B`, **215 dataflows** across agencies `ECB`, `ECB.DISS`, `ESTAT`, `EUROSTAT`, `IMF`. *(Note: `/service/dataflow/ESRB` returns `404` — use `ECB` or `all`.)*
  - DSD + Codelists: `GET /service/datastructure/ECB/ECB_EXR1?references=children` (`Accept: application/xml`) → **`200 OK`**, `481,746 B`.
  - Observations (CSV): `GET /service/data/EXR/D.USD.EUR.SP00.A?lastNObservations=2&format=csvdata` → **`200 OK`**, comma CSV (`TIME_PERIOD,OBS_VALUE,OBS_STATUS`).
  - Observations (JSON): `GET /service/data/EXR/D.USD.EUR.SP00.A?lastNObservations=2&format=jsondata` → **`200 OK`**.
  - Incremental sync: `GET /service/data/EXR/D.USD.EUR.SP00.A?updatedAfter=2026-11-25T00:00:00Z&format=csvdata` → **`200 OK`**.
- **Live-verified canonical series:**
  - `FM/B.U2.EUR.4F.KR.DFR.LEV` (Deposit Facility Rate)
  - `FM/B.U2.EUR.4F.KR.MRR_FR.LEV` (Main Refinancing Operations — fixed rate)
  - `FM/B.U2.EUR.4F.KR.MLFR.LEV` (Marginal Lending Facility)
  - `EST/B.EU000A2X2A25.WT` (€STR volume-weighted trimmed mean)
  - `EXR/D.USD.EUR.SP00.A` (EUR/USD daily reference rate)
  - `YC/B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y` (10Y AAA Euro Area spot yield)
  - `ICP/M.U2.N.000000.4.ANR` (Euro Area HICP YoY inflation)
- **Other key dataflows:** `BSI` (M1/M2/M3, MFI balance sheets), `MIR` (bank lending/deposit rates), `BLS` (Bank Lending Survey), `MNA`/`QSA` (national/sector accounts), `ILM` (Eurosystem liquidity), `CBD2`/`SUP` (banking supervision).
- **Verified quirks:**
  - `dataflow` returns **`406 Not Acceptable`** if `Accept: application/vnd.sdmx.structure+json` is sent; always request `Accept: application/xml`.
  - Empty dot segments act as wildcards (`D..EUR.SP00.A`).
- **Target Phase:** **Phase 1 (MVP)**

### 2. Bank of England (BoE)
- **Warehouse:** Statistical Interactive Database (IADB)
- **Docs:** <https://www.bankofengland.co.uk/boeapps/database/help.asp> · Portal: <https://www.bankofengland.co.uk/boeapps/database/>
- **Protocol:** HTTP query-string CSV (no SDMX)
- **Base URL:** `https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp`
- **Auth:** None (free, keyless)
- **Live-verified endpoint (2026-11-30):**
  - Batch 4 series with titles (`CSVF=TT`):
    `GET /_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=20/Nov/2026&Dateto=30/Nov/2026&SeriesCodes=IUDBEDR,IUDSOIA,IUDMNPY,XUDLUSS&CSVF=TT&UsingCodes=Y&VPD=Y&VFD=N` → **`200 OK`** (`application/csv`).
- **Live-verified canonical series:**
  - `IUDBEDR` — Official Bank Rate
  - `IUDSOIA` — Daily Sterling overnight index average (SONIA) rate
  - `IUDMNPY` — 10-year nominal par gilt yield
  - `XUDLUSS` — Spot exchange rate, US$ into Sterling
- **Discovery & Verified quirks:**
  - **No native catalog/search API.** `centralbank-data` ships a curated BoE series catalog.
  - **`CSVF=TT` returns authoritative series descriptions** in a preamble block (`SERIES,DESCRIPTION` followed by `IUDBEDR,Official Bank Rate`, etc.) before the blank-line-separated observation table — use `CSVF=TT` (not `TN`) so titles are always populated!
  - Requires a non-empty `User-Agent` header.
  - Query dates must be `DD/Mon/YYYY` (`20/Nov/2026`); CSV dates return as `DD Mon YYYY` (`27 Nov 2026`) and must be normalized to ISO `YYYY-MM-DD`.
  - Multiple series can be batched via comma-separated `SeriesCodes`.
- **Target Phase:** **Phase 2**

---

## Tier 2 — SDMX-Native European Central Banks & Hubs (Phase 2)

All four below ride on the exact same zero-dep SDMX engine built in Phase 1.

### 3. Deutsche Bundesbank (Germany — `bbk`)
- **Warehouse:** Bundesbank Time Series Database
- **Docs:** <https://www.bundesbank.de/en/statistics/time-series-databases/help-for-sdmx-web-service>
- **Protocol:** SDMX 2.1 REST
- **Base URL:** `https://api.statistiken.bundesbank.de/rest/`
- **Auth:** None
- **Live-verified endpoints (2026-11-30):**
  - Dataflows: `GET /rest/metadata/dataflow/BBK` (`Accept: application/xml`) → **`200 OK`**, `43,826 B`, **94 dataflows**. *(Note the `/metadata/` path segment! `/rest/dataflow/BBK` returns `404`.)*
  - Observations (SDMX-CSV): `GET /rest/data/BBEX3/D.USD.EUR.BB.AC.000?lastNObservations=2&format=sdmx_csv` → **`200 OK`**, semicolon (`;`) CSV with standard `TIME_PERIOD` / `OBS_VALUE` columns!
  - Observations (SDMX-XML): `Accept: application/vnd.sdmx.genericdata+xml;version=2.1` → **`200 OK`**.
- **Verified quirks:**
  - **SDMX-JSON is NOT supported** (`Accept: application/vnd.sdmx.data+json` returns **`406`**). Always use `format=sdmx_csv` (cleanest) or SDMX-XML.
  - Note the difference between `format=csv` (Bundesbank proprietary wide CSV with BOM + `*_FLAGS`) and `format=sdmx_csv` (standard tidy SDMX-CSV with `;` delimiter). Always prefer `format=sdmx_csv`.
- **Key datasets:** `BBEX3` (FX), `BBSIS` (Svensson Bund yield curves), `BBK01` (classic macro/money), `BBFB1`, `BBDE1`.

### 4. Norges Bank (Norway — `nb`)
- **Warehouse:** Norges Bank Data API
- **Docs:** <https://www.norges-bank.no/en/topics/Statistics/open-data/>
- **Protocol:** SDMX 2.1 REST (`csv`, `sdmx-json`, `sdmx-ml`)
- **Base URL:** `https://data.norges-bank.no/api/`
- **Auth:** None
- **Live-verified endpoints (2026-11-30):**
  - Dataflows: `GET /api/dataflow/NB?detail=allstubs` (`Accept: application/xml`) → **`200 OK`**, `10,259 B`, **24 dataflows**.
  - FX (CSV): `GET /api/data/EXR/B.USD.NOK.SP?lastNObservations=2&format=csv` → **`200 OK`**, semicolon (`;`) SDMX-CSV (`2026-11-27`, `9.7518`).
  - Policy rate (CSV): `GET /api/data/IR/B.KPRA.SD.?lastNObservations=2&format=csv` → **`200 OK`**, semicolon (`;`) SDMX-CSV (`2026-11-26`, `4.5`). *(Note trailing dot wildcard in `B.KPRA.SD.`.)*

### 5. Bank for International Settlements (`bis`)
- **Warehouse:** BIS Data Portal
- **Docs:** <https://stats.bis.org/api-doc/v2/>
- **Protocol:** SDMX v2 REST (JSON metadata, CSV/JSON/XML data)
- **Base URL:** `https://stats.bis.org/api/v2/`
- **Auth:** None
- **Live-verified endpoints (2026-11-30):**
  - Dataflows: `GET /api/v2/structure/dataflow/BIS?detail=allstubs` (`Accept: application/json`) → **`200 OK`**, `15,316 B`, **29 dataflows**.
  - Policy rates: `GET /api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D.XM?lastNObservations=2&format=csv` → **`200 OK`**, comma SDMX-CSV (`2026-11-24`, `2.5`, `A`).
- **Strategic value:** Provides harmonized cross-country series (`WS_CBPOL` policy rates, `WS_LONG_CPI`, `WS_SPP` property prices, `WS_TC` credit, `WS_EER` effective FX, `WS_LBS_D_PUB` banking) covering **all** European & UK central banks — including smaller/WAF-gated NCBs.

### 6. Eurostat (`estat`)
- **Warehouse:** Eurostat Dissemination Database
- **Docs:** <https://wikis.ec.europa.eu/display/EUROSTATHELP/API+-+Getting+started+with+statistics+API>
- **Protocol:** SDMX 2.1 & 3.0 REST (`SDMX-CSV`, JSON-stat 2.0, SDMX-XML)
- **Base URL:** `https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/`
- **Auth:** None
- **Live-verified endpoints (2026-11-30):**
  - Dataflows: `GET /sdmx/2.1/dataflow/ESTAT?detail=allstubs` (`Accept: application/xml`) → **`200 OK`**, **`7,081,852 B` (7.08 MB)**, **8,167 dataflows**.
  - Observations: `GET /sdmx/2.1/data/prc_hicp_manr/M.RCH_A.CP00.EA?lastNObservations=2&format=SDMX-CSV` → **`200 OK`**, comma SDMX-CSV (`2025-12`, `2.0`).
- **Verified quirk:** Catalog is **7.08 MB** — must NEVER sync automatically on startup; keep Eurostat catalog sync explicit/opt-in (`cbdata sync-catalog --provider estat`) and ship a curated macro seed (`prc_hicp_manr`, `namq_10_gdp`, `une_rt_m`, `gov_10dd_edpt1`).

---

## Tier 3A — Clean Non-SDMX European Warehouses (Phase 3A)

### 7. Swiss National Bank (`snb`)
- **Warehouse:** SNB Data Portal
- **Docs:** <https://data.snb.ch/en/help> · Portal: <https://data.snb.ch/>
- **Protocol:** REST Cube API (JSON dimensions + semicolon CSV observations)
- **Base URL:** `https://data.snb.ch/api/cube/{cubeId}/`
- **Auth:** None
- **Live-verified cubes & dimensions (2026-11-30):**
  - `snbgwdzid` → **`200 OK`**, `D0=['LZ', 'SARON', 'ENG', 'ZIGBL']` (**contains BOTH SNB policy rate `LZ` AND `SARON`!** Note: `snbzrepo` does not exist — `404`.)
  - `zirepo` → **`200 OK`** (repo/money market rates, `D0=['H0', 'H6', 'H7', 'H8']`)
  - `zimoma` → **`200 OK`** (money market rates)
  - `snboffzisa` → **`200 OK`** (official interest rates)
  - `rendoblim` → **`200 OK`** (Swiss Confederation bond yields, `D0=['D0_0']`)
  - `devkum` → **`200 OK`** (FX rates, `D0=['M0','M1']`, `D1=[...]`)
  - `snbimfra` → **`200 OK`** (IMF/macro reserves)
  - Data CSV: `GET /api/cube/snbgwdzid/data/csv/en?fromDate=2026-01` → **`200 OK`**, UTF-8 BOM + 2-line `CubeId`/`PublishingDate` metadata preamble + semicolon (`;`) CSV.

### 8. Sveriges Riksbank (`riksbank`)
- **Warehouse:** SWEA (Interest & Exchange Rates) + SWESTR API
- **Docs:** <https://developer.api.riksbank.se/>
- **Protocol:** REST JSON (OpenAPI 3.0)
- **Base URLs:**
  - SWEA: `https://api.riksbank.se/swea/v1/`
  - SWESTR: `https://api.riksbank.se/swestr/v1/` *(separate API! Querying `SWESTR` on `/swea/v1/` returns `204 No Content`.)*
- **Auth:** None for anonymous tier (rate-limited; optional free `Ocp-Apim-Subscription-Key` header lifts limits)
- **Live-verified endpoints (2026-11-30):**
  - Series catalog: `GET /swea/v1/Series` → **`200 OK`**, **117 series** (`SECBREPOEFF`, `SEGVB2YC`, `SEGVB5YC`, `SEGVB10YC`, `EUDP3MEUR`, etc. — note `SEGVB10YC`, not `SEGVB10Y`!).
  - Policy rate: `GET /swea/v1/Observations/SECBREPOEFF/2026-01-01` → **`200 OK`**, `[{"date":"2026-01-02","value":1.75},...]`.
  - SWESTR overnight rate: `GET /swestr/v1/all/SWESTR?fromDate=2026-11-20` → **`200 OK`**, `[{"rate":1.878,"date":"2026-11-20","pctl12_5":1.76,"pctl87_5":1.90,"volume":65508,...}]`.

### 9. Banque de France (`bdf`)
- **Warehouse:** Webstat
- **Docs:** <https://webstat.banque-france.fr/api/explore/v2.1/console>
- **Protocol:** Opendatasoft Explore API v2.1 (JSON, CSV, Parquet)
- **Base URL:** `https://webstat.banque-france.fr/api/explore/v2.1/`
- **Auth:** None (optional free API key for higher quota)
- **Live-verified endpoints (2026-11-30):**
  - Catalog: `GET /catalog/datasets?limit=3` → **`200 OK`**, **`42,804` datasets** (each dataset ID is a lowercased hyphenated SDMX key, e.g. `bsi1-m-fr-n-a-a30-a-1-u6-0000-z01-e`).
  - Records: `GET /catalog/datasets/{dataset_id}/records?limit=1` → **`200 OK`** JSON.
- **Verified quirk:** `select=metas` fails with `ODSQLError`; use default fields or specific ODS metadata columns. Because of the 42,804-dataset catalog, use live ODS full-text search (`/catalog/datasets?where=...`) rather than syncing the entire catalog locally.

### 10. Banco de Portugal (`bportugal`)
- **Warehouse:** BPstat
- **Docs:** <https://bpstat.bportugal.pt/data/docs>
- **Protocol:** REST JSON + JSON-stat 2.0
- **Base URL:** `https://bpstat.bportugal.pt/data/v1/`
- **Auth:** None
- **Live-verified endpoints (2026-11-30):**
  - Domains: `GET /data/v1/domains/?lang=EN` → **`200 OK`**.
  - Datasets: `GET /data/v1/domains/1/datasets/?lang=EN&page_size=2` → **`200 OK`** (JSON-stat 2.0).

### 11. Danmarks Nationalbank (`nationalbanken`)
- **Warehouse:** Nationalbanken StatBank (hosted on Statistics Denmark's StatBank v1 API under `DN*` table IDs)
- **Docs:** <https://www.dst.dk/en/Statistik/brug-statistikken/muligheder-i-statistikbanken/api>
- **Protocol:** StatBank / PxWeb REST v1 (JSON, CSV)
- **Base URL:** `https://api.statbank.dk/v1/` *(Note: `nationalbanken.statbank.dk/api/v1/` and `nationalbanken.statistikbank.dk/api/v1/` both return `404` HTML framesets; the real API host is `api.statbank.dk/v1/`!)*
- **Auth:** None
- **Live-verified endpoints (2026-11-30):**
  - Table discovery: `GET /v1/tables?lang=en&format=JSON` → **`200 OK`**, filter by `id.startswith("DN")` (`DNRENTD`, `DNVALD`, `DNVALM`, `DNBOPM`, `DNIIP`, `DNSOSB`, etc.).
  - Table metadata: `GET /v1/tableinfo/DNRENTD?lang=en&format=JSON` → **`200 OK`** (`"Interest rates by item, country, methodology and time"`).

---

## Tier 3B — Narrow / Specialized European Adapters (Phase 3B)

*(These banks expose narrower public APIs — primarily FX, reference rates, or report-based XML — while their broader macro/policy-rate histories are already covered cleanly via **BIS** and **ECB**.)*

### 12. Narodowy Bank Polski (`nbp`) — *FX & Gold*
- **Docs:** <https://api.nbp.pl/en.html> · **Base URL:** `https://api.nbp.pl/api/` · **Auth:** None
- **Live-verified:** `GET /api/exchangerates/tables/A/?format=json` → **`200 OK`** (`231/A/NBP/2026`).
- **Quirk:** Max **367 days** per request; adapter must automatically chunk longer date ranges.

### 13. Czech National Bank (`cnb`) — *FX & PRIBOR*
- **Docs:** <https://api.cnb.cz/cnbapi/swagger-ui.html> · **Base URL:** `https://api.cnb.cz/cnbapi/` · **Auth:** None
- **Live-verified:**
  - `GET /cnbapi/exrates/daily` → **`200 OK`** JSON
  - `GET /cnbapi/pribor/daily` → **`200 OK`** JSON (`ONE_DAY`, etc.)

### 14. Banca d'Italia (`bdi`) — *FX REST API*
- **Docs:** <https://tassidicambio.bancaditalia.it/terzevalute-wf-web/> · **Base URL:** `https://tassidicambio.bancaditalia.it/terzevalute-wf-web/rest/v1.0/` · **Auth:** None
- **Live-verified:**
  - `GET /currencies` → **`200 OK`** (`212` currencies)
  - `GET /latestRates?lang=en` → **`200 OK`** (`171` rates)
- **Note:** Legacy `a2a.bancaditalia.it` SDMX endpoints returned `404`; the BDS web portal (`infostat.bancaditalia.it/GIAVAInquiry-public/ng/`) is an Angular SPA without a documented public SDMX REST endpoint. Broader Italian monetary/macro data is available via ECB (`IT` reference area) and BIS.

### 15. Bank of Finland (`bof`) — *FX Reference Rates*
- **Base URL:** `https://api.boffsaopendata.fi/referencerates/v2/api/V2` · **Auth:** None
- **Live-verified:** `GET /referencerates/v2/api/V2` → **`200 OK`**.
- **Critical quirk:** Response header declares `application/json; charset=utf-16`, and the body is **`UTF-16LE` without a BOM** (`b'[\x00\r\x00\n\x00...'`). Standard `r.text` / `r.json()` throws `UnicodeDecodeError` unless decoded explicitly as `utf-16-le`!

### 16. Oesterreichische Nationalbank (`oenb`) — *ISAweb XML*
- **Docs:** <https://www.oenb.at/en/Statistics/User-Defined-Tables/webservice.html> · **Base URL:** `https://www.oenb.at/isadataservice/` · **Auth:** None
- **Live-verified:**
  - `GET /isadataservice/content?lang=EN&report=1.1` → **`200 OK`** XML (lists report structure).
  - `GET /isadataservice/data?lang=EN&report=1.1&hierid=...&pos=...` → requires both `hierid` and `pos` query parameters (omitting them returns an XML `<errors>` payload with HTTP `200`).

### 17. Magyar Nemzeti Bank (`mnb`) — *SOAP FX*
- **Docs:** <https://www.mnb.hu/en/arfolyam-lekerdezes> · **Base URL:** `https://www.mnb.hu/arfolyamok.asmx` · **Auth:** None
- **Live-verified:** `GET /arfolyamok.asmx?WSDL` → **`200 OK`** XML. Legacy SOAP 1.1/1.2 service for FX only; Hungary's policy rate and macro indicators are more cleanly sourced via **BIS**.

---

## Deferred / Blocked by Upstream WAF or Missing Catalog

Documented honestly after live testing on **2026-11-30**:

### 18. National Bank of Belgium (`nbb`) — *Blocked (TCP Reset)*
- **Tested:** `https://stat.nbb.be/` and `https://stat.nbb.be/restsdmx/sdmx.ashx/GetDataStructure/...` over both HTTP/2 and HTTP/1.1.
- **Observed:** Immediate `ReadError: [Errno 104] Connection reset by peer` (upstream WAF/TLS fingerprinting or network filtering).
- **Status:** **Deferred.** Belgian macro/monetary series remain available through **ECB** (`BE` reference area) and **Eurostat**.

### 19. De Nederlandsche Bank (`dnb`) — *Blocked (WAF 403 + Undocumented APIM Key)*
- **Tested:** `https://data.dnb.nl/` (NXDOMAIN), `https://developer.dnb.nl/` (no A/AAAA record), `https://www.dnb.nl/en/statistics/data-search/` (`403 Access Denied` — Akamai WAF), `https://api.dnb.nl/` (`404 Resource not found` — Azure APIM).
- **Status:** **Deferred.** Dutch macro/monetary series remain available through **ECB** (`NL` reference area) and **Eurostat**.

### 20. Banco de España (`bde`) — *Deferred (No Public Catalog Discovery)*
- **Tested:** `https://app.bde.es/bierest/resources/srdatosapp/listaSeries` and `favoritas`.
- **Observed:** The `bierest` JSON API is live and keyless (no special headers required — invalid series names return structured JSON `errNum: 412` or `errNum: 404`), **but** it requires exact internal BdE series aliases and has no verified public catalog listing endpoint; legacy `/webbe/.../csv/be_1_1.csv` paths returned `404`.
- **Status:** **Deferred** until a curated/verified BdE series catalog is mapped. Spanish macro/monetary series remain available through **ECB** (`ES` reference area) and **Eurostat**.
