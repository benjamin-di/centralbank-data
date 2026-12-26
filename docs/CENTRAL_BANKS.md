# European & UK Central Bank Data Warehouses

Live-verified technical reference for the supported European & UK central bank / statistical warehouses, plus documented parked and blocked institutions. Every endpoint, HTTP status, payload size, and quirk below was verified live on **2026-11-30**.

---

## Protocol Taxonomy (10 Targeted Providers)

| Family | Protocol / Format | Institutions | Phase |
|---|---|---|---|
| **1. SDMX 2.1 / v2 REST** | SDMX-CSV data + XML/JSON structures (per-provider dialect TOML) | **ECB**, **BIS**, **Bundesbank**, **Norges Bank**, **Eurostat**, **NBB** | Phase 1 (ECB), Phase 2 (5 profiles) |
| **2. Legacy CSV** | Query-string CSV with `CSVF=TT` title preamble | **Bank of England (IADB)** | Phase 2 |
| **3. Custom REST / Cube** | JSON metadata + JSON/CSV observations | **SNB**, **Sveriges Riksbank** (SWEA + SWESTR) | Phase 3 |
| **4. StatBank v1 REST** | Statistics Denmark StatBank v1 (`POST /v1/data`) | **Danmarks Nationalbank** (`DN*` tables) | Phase 3 |

---

## Phase 1 — European Central Bank (ECB)

### 1. European Central Bank (`ecb`)
- **Warehouse:** ECB Data Portal (ex-SDW) · Docs: <https://data.ecb.europa.eu/help/api/overview>
- **Protocol:** SDMX 2.1 REST · **Base URL:** `https://data-api.ecb.europa.eu/service/` · **Auth:** None
- **Live-verified endpoints (2026-11-30):**
  - Dataflows (all hosted agencies): `GET /service/dataflow/all` (`Accept: application/xml`) → **`200 OK`**, `147 KiB` uncompressed (`12.6 KiB` gzip), **215 dataflows** across `ECB`, `ECB.DISS`, `ESTAT`, `EUROSTAT`, `IMF`. *(Do **not** pass `?detail=allstubs` — `allstubs` drops `<str:Structure>` DSD references needed by `cb_describe_dataset`. `/service/dataflow/ESRB` returns `404`; `Accept: structure+json` returns `406`.)*
  - DSD + Codelists: `GET /service/datastructure/ECB/ECB_EXR1?references=children` (`Accept: application/xml`) → **`200 OK`**, `481 KiB`.
  - Observations (full CSV): `GET /service/data/EXR/D.USD.EUR.SP00.A?format=csvdata` → **`200 OK`** (`44 KiB` gzip / `1.49 MiB` decoded; preserves `OBS_STATUS`, `UNIT`, `UNIT_MULT`, `TITLE`). Supports `If-Modified-Since` → **`304 Not Modified`**. *(Do **not** use `detail=dataonly`: it strips `OBS_STATUS`, `UNIT`, `UNIT_MULT`, and `TITLE`, breaking datasets like `BSI` where `UNIT_MULT=6` and `OBS_STATUS=P`.)*
- **Live-verified canonical series:**
  - `ecb:FM:D.U2.EUR.4F.KR.DFR.LEV` — Deposit Facility Rate (daily rate-in-force, `2026-11-30`; prefer `D` over change-date-only `B`; use curated title since ECB's raw `TITLE` says `"date of changes (raw data)"`)
  - `ecb:FM:D.U2.EUR.4F.KR.MRR_FR.LEV` — Main Refinancing Operations (fixed rate; note historical gap 2000-06-28 to 2008-10-14)
  - `ecb:FM:D.U2.EUR.4F.KR.MLFR.LEV` — Marginal Lending Facility
  - `ecb:EST:B.EU000A2X2A25.WT` — €STR volume-weighted trimmed mean
  - `ecb:EXR:D.USD.EUR.SP00.A` — EUR/USD daily reference rate
  - `ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y` — 10Y AAA Euro Area spot yield
  - `ecb:HICP:M.U2.N.000000.4D0.ANR` — Euro Area HICP YoY inflation (`2026-10 = 4.0`; replaced the legacy `ICP` dataflow discontinued on 4 Feb 2026)
- **Other key dataflows:** `BSI` (`UNIT_MULT=6`, `OBS_STATUS=P`), `MIR` (~60d publication lag), `BLS`, `MNA`/`QSA` (uses `UNIT_MEASURE` dimension instead of `UNIT`), `ILM`, `CBD2`/`SUP` (quarterly, ~150d lag).
- **Verified quirks:**
  - Error shapes: unknown series/dataflow returns `404 application/problem+json`; wrong dimension count returns `400 text/html` (~12 KiB); empty date window returns `200` with an empty body.
  - Weekly series use `YYYY-Www`; half-yearly series use `FREQ=H` or `S` with `YYYY-S[1-2]`; irregular/event series use `FREQ=E`.

---

## Phase 2 — UK & 5 SDMX-Native European Hubs

### 2. Bank of England (`boe`)
- **Warehouse:** Statistical Interactive Database (IADB) · Docs: <https://www.bankofengland.co.uk/boeapps/database/help.asp>
- **Protocol:** HTTP query-string CSV · **Base URL:** `https://www.bankofengland.co.uk/boeapps/database/_iadb-fromshowcolumns.asp` · **Auth:** None
- **Live-verified endpoint (2026-11-30):**
  - `GET /_iadb-fromshowcolumns.asp?csv.x=yes&Datefrom=20/Nov/2026&Dateto=30/Nov/2026&SeriesCodes=IUDBEDR,IUDSOIA,IUDMNPY,XUDLUSS&CSVF=TT&UsingCodes=Y&VPD=Y&VFD=N` → **`200 OK`**, `SERIES,DESCRIPTION` preamble + tabular data.
- **Verified quirks:**
  - **No native search API**: ships with a curated BoE series catalog; `CSVF=TT` supplies authoritative titles.
  - **Invalid batch code error:** one bad code returns **`302 Found → ErrorPage.asp?ei=1131`** on the same host — must intercept before redirect-following or HTML parsing.
  - **Blank trailing cells:** latest row can have a blank cell for one series (e.g. `26 Nov 2026,4,` when SONIA hasn't published yet).
  - **Date ambiguity:** monthly series (e.g. `LPMAUYN`) emit `30 Jun 2026` (identical shape to daily rows); period normalization must use catalog frequency.

### 3. Bank for International Settlements (`bis`)
- **Warehouse:** BIS Data Portal · Docs: <https://stats.bis.org/api-doc/v2/>
- **Protocol:** SDMX v2 REST · **Base URL:** `https://stats.bis.org/api/v2/` · **Auth:** None
- **Live-verified (2026-11-30):**
  - Dataflows: `GET /api/v2/structure/dataflow/BIS?detail=allstubs` (`Accept: application/json`) → **`200 OK`**, `15 KiB`, **29 dataflows**.
  - Policy rates: `GET /api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D.XM?lastNObservations=2&format=csv` → **`200 OK`**, comma CSV.
- On 2026-12-26, both API versions returned 503. The [official archives](https://data.bis.org/bulkdownload) at `/static/bulk/{dataset}_csv_col.zip` provided current values for 225 curated series across `WS_CBPOL`, `WS_LONG_CPI`, `WS_SPP` and `WS_TC`. Each row repeats its dimension codes in the `Series` column. The `WS_XRU` CSV expands to 52,351,156 bytes and is excluded.
- **Verified quirks:** No `KEY`/`DATAFLOW` column in CSV; `UNIT_MEASURE` uses opaque numeric codes (e.g. `368` → `"Per cent per year"` via BIS's `595 KiB` JSON DSD `CL_BIS_UNIT`); `updatedAfter` returns the entire series (`5.9 MiB`), not a delta; `WS_CBPOL` can lag ~6–10 days (`max_age_days >= 14`).

### 4. Deutsche Bundesbank (`bbk`)
- **Warehouse:** Bundesbank Time Series Database · Docs: <https://www.bundesbank.de/en/statistics/time-series-databases/help-for-sdmx-web-service>
- **Protocol:** SDMX 2.1 REST · **Base URL:** `https://api.statistiken.bundesbank.de/rest/` · **Auth:** None
- **Live-verified (2026-11-30):**
  - Dataflows: `GET /rest/metadata/dataflow/BBK` (`Accept: application/xml`) → **`200 OK`**, `44 KiB`, **94 dataflows**. *(Note `/metadata/` path.)*
  - Observations: `GET /rest/data/BBEX3/D.USD.EUR.BB.AC.000?format=sdmx_csv` → **`200 OK`**. *(SDMX-JSON returns `406`.)*
- **Verified quirks:**
  - **Locale-dependent delimiter & titles:** sending `Accept-Language: en` switches delimiter from `;` to `,` and `BBK_TITLE` to `BBK_TITLE_ENG` — pin `Accept-Language: en` in `bbk.toml`.
  - **Missing-value token `"."`:** weekends/holidays use `"."` with `OBS_STATUS=K` (3,047 of 10,193 rows), and `OBS_STATUS` column is omitted when absent.
  - Ignores `updatedAfter` (returns full 1999→2026 history, `3.4 MiB`).

### 5. Norges Bank (`nb`)
- **Warehouse:** Norges Bank Data API · Docs: <https://www.norges-bank.no/en/topics/Statistics/open-data/>
- **Protocol:** SDMX 2.1 REST · **Base URL:** `https://data.norges-bank.no/api/` · **Auth:** None
- **Live-verified (2026-11-30):**
  - Dataflows: `GET /api/dataflow/NB?detail=allstubs` → **`200 OK`**, `10 KiB`, **24 dataflows**.
  - Key datasets: `EXR/B.USD.NOK.SP`, `IR/B.KPRA.SD.R` (policy rate), `SHORT_RATES` (NOWA overnight rate), `GOVT_GENERIC_RATES/B.10Y.GBON` (10Y Norwegian government bond).
- **Verified quirks:** Semicolon CSV interleaving code + label columns (`FREQ;Frequency;...`) with no `KEY`/`TITLE`/`OBS_STATUS` columns.

### 6. Eurostat (`estat`)
- **Warehouse:** Eurostat Dissemination Database · Docs: <https://wikis.ec.europa.eu/display/EUROSTATHELP/API+-+Getting+started+with+statistics+API>
- **Protocol:** SDMX 2.1 REST · **Base URL:** `https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/` · **Auth:** None
- **Live-verified (2026-11-30):**
  - Dataflows: `GET /sdmx/2.1/dataflow/ESTAT?detail=allstubs` → **`200 OK`**, **`7.08 MiB` XML**, **8,167 dataflows** (**must remain lazy/explicit-sync only**).
  - Headline HICP: `GET /sdmx/2.1/data/prc_hicp_minr/M.RCH_A.TOTAL.EA?lastNObservations=2&format=SDMX-CSV` → **`200 OK`** (`2026-10`; note `TOTAL`, not `CP00`).
- **Verified quirks:** Lowercase dimension columns, `OBS_FLAG` (not `OBS_STATUS`), no `KEY`/`TITLE`/`UNIT_MULT`, ignores `updatedAfter`.

### 7. National Bank of Belgium (`nbb`)
- During scheduled maintenance on 2026-12-26, the API redirected to a page on `www.nbb.be`. The original endpoint resumed service the same day. Keep the allowlist restricted to the data host.
- **Warehouse:** NBB.Stat (SDMX 2.1 dissemination service)
- **Protocol:** SDMX 2.1 REST · **Base URL:** `https://nsidisseminate-stat.nbb.be/rest/` · **Auth:** None
- **Live-verified (2026-11-30):**
  - Dataflows: `GET /rest/dataflow/BE2?detail=allstubs` → **`200 OK`**, **196 dataflows** under agency `BE2` (`224` under `all`); SDMX-CSV works for `DF_EXR`. *(Legacy `stat.nbb.be` resets TCP connections and must not be used.)*

---

## Phase 3 — Non-Eurozone European Sovereigns

### 8. Swiss National Bank (`snb`)
- **Warehouse:** SNB Data Portal · Docs: <https://data.snb.ch/en/help>
- **Protocol:** REST Cube API · **Base URL:** `https://data.snb.ch/api/cube/{cubeId}/` · **Auth:** None
- **Live-verified (2026-11-30):**
  - `snbgwdzid` (`D0=['LZ', 'SARON', ...]`, 7 items total — holds **both** SNB policy rate and SARON), `zirepo`, `zimoma`, `snboffzisa`, `devkum`.
  - Single-series filtering: `?dimSel=D0(M0),D1(USD1)` avoids full-cube downloads.
- **Verified quirks:** UTF-8 BOM + 2-line preamble + `;` CSV; `devkum` mixes per-1 (`USD1`, `EUR1`) and per-100 (`DKK100`, `NOK100`) quotes (must normalize explicitly); `rendoblim` stopped at `2025-07` (verify live 10Y cube before Phase 3 coding).

### 9. Sveriges Riksbank (`riksbank`)
- **Warehouse:** SWEA + SWESTR APIs · Docs: <https://developer.api.riksbank.se/>
- **Protocol:** REST JSON · **Base URLs:** `https://api.riksbank.se/swea/v1/` and `https://api.riksbank.se/swestr/v1/` · **Auth:** Optional free `Ocp-Apim-Subscription-Key`
- **Live-verified (2026-11-30):**
  - SWEA: `GET /swea/v1/Series` (**117 series**, e.g. `SECBREPOEFF`, `SEGVB10YC`) and `/Observations/{seriesId}/{fromDate}`.
  - SWESTR: `GET /swestr/v1/all/SWESTR?fromDate=...` (`rate`, `pctl12_5`, `pctl87_5`, `volume`). *(Querying `SWESTR` on `/swea/v1/` returns `204`.)*

### 10. Danmarks Nationalbank (`nationalbanken`)
- **Warehouse:** Statistics Denmark StatBank API v1 (`DN*` tables) · Docs: <https://www.dst.dk/en/Statistik/brug-statistikken/muligheder-i-statistikbanken/api>
- **Protocol:** StatBank v1 REST (not PxWeb) · **Base URL:** `https://api.statbank.dk/v1/` · **Auth:** None
- **Live-verified (2026-11-30):**
  - `107` `DN*` tables of 2,325 (`DNRENTD`, `DNVALD`, `DNBOPM`, `DNIIP`, etc.). `tableinfo/DNRENTD` is `439 KiB`.
  - Requires `POST /v1/data` selecting every variable explicitly (`400 EXTRACT-NOTALLOWED` otherwise) and returns `YYYYMmmDdd` dates.

- On 2026-12-26, StatBank timed out. The [official rate chart feed](https://webapi.nationalbanken.dk/api/interestrates?lang=en) supplied effective dates for certificates of deposit (`IND`, `OIBNAA`) and the discount rate (`DIS`, `ODKNAA`). A change date is never advanced to today.

### 11. UK Office for National Statistics (`ons`)
- **Warehouse:** ~58,800 time series (licence: Open Government Licence v3.0) · Docs: <https://developer.ons.gov.uk/>
- **Protocol:** REST JSON · **Base URL:** `https://api.beta.ons.gov.uk/v1` · **Auth:** None
- **Live-verified (2026-12-22):**
  - `GET /data?uri=<address>` returns monthly, quarterly and annual values of one series in one document. The address contains a topic path that cannot be derived from the code, so curated series store it and others are looked up.
  - `GET /search?content_type=timeseries&cdids=<code>` finds the address; `dataset_ids=` and `q=` search one dataset.
  - `D7G7` (CPI) agrees with BIS `WS_LONG_CPI:M.GB.771` over 454 months to within rounding and appears about a month earlier.

### 12. OECD (`oecd`)
- **Warehouse:** OECD Data Explorer · Docs: <https://www.oecd.org/en/data/insights/data-explainers/2024/09/api.html>
- **Protocol:** SDMX 2.1 REST · **Base URL:** `https://sdmx.oecd.org/public/rest` · **Auth:** None
- **Live-verified (2026-12-22):**
  - `KEI` is `OECD.SDD.STES,DSD_KEI@DF_KEI,`; an empty version means the newest. Keys start with an ISO-3 area code.
  - `EARNINGS` is `OECD.SDD.TPS,DSD_EAR@DF_HOU_EAR,` and `ACTIVITY` is `OECD.SDD.STES,DSD_STES@DF_INDSERV,` (2026-12-23).
  - Curated countries are exactly those whose series was up to date on that day.

### 13. US Federal Reserve Board (`fed`) and Bureau of Economic Analysis (`bea`)
- **Fed:** Data Download Program, `https://www.federalreserve.gov/datadownload/Output.aspx` with a release and a package hash. Rows describe the columns: unit, multiplier, currency.
- **BEA:** `https://apps.bea.gov/national/Release/TXT/` holds `NipaDataM.txt`, `NipaDataQ.txt`, `NipaDataA.txt` (sorted by series code) and `SeriesRegister.txt` (label, metric, calculation, scale).
- **Live-verified (2026-12-22):** core PCE inflation 3.3% for October 2026, M2 USD 23,532.8 billion for October 2026.

---

### 14. International Monetary Fund (`imf`)

On 2026-12-26, the [Labour Force Statistics](https://data.imf.org/en/datasets/LS) annual ILO series `BTN.U.PT.A` reported Bhutan’s 2024 unemployment rate. The World Economic Outlook national-definition series `BTN.LUR.A` ended in 2023 despite a later last-actual-year attribute. Each ID retains its own history. Comparisons use the former.

## Parked / Out-of-Scope European Central Banks

Documented for completeness after live verification on **2026-11-30** (their headline FX and policy rates are already covered via **ECB** and **BIS**):

- **Narrow FX / SOAP APIs (parked):**
  - **NBP (Poland)**: `api.nbp.pl/api/` (FX/gold only; 93-day cap on `tables/A`, 367-day cap on single currency).
  - **CNB (Czechia)**: `api.cnb.cz/cnbapi/` (`exrates/daily`, `pribor/daily`).
  - **Banca d'Italia (Italy)**: `tassidicambio.bancaditalia.it/terzevalute-wf-web/rest/v1.0/` (FX only, defaults to `text/csv`; legacy `a2a` SDMX returns `404`).
  - **Bank of Finland**: `api.boffsaopendata.fi/referencerates/v2/api/V2` (FX only, **UTF-16LE without BOM**, `DD.MM.YYYY` dates, comma decimals).
  - **OeNB (Austria)**: `oenb.at/isadataservice/` (report-based XML requiring `hierid` + `pos`).
  - **MNB (Hungary)**: `mnb.hu/arfolyamok.asmx` (legacy SOAP FX).
- **Redundant or blocked Eurozone NCBs (parked):**
  - **Banque de France (Webstat)**: `webstat.banque-france.fr/api/explore/v2.1/` — 42,803 of 42,804 datasets have `has_records: false` anonymously (`{"total_count": 0}`).
  - **DNB (Netherlands)**: `data.dnb.nl`/`developer.dnb.nl` fail DNS, `www.dnb.nl` returns Akamai `403`, `api.dnb.nl` requires an undocumented APIM key.
