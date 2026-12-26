# Provider Capability Matrix

Scope, phase, protocol, catalog size, and live-verified limits (as of **2026-12-22**).

## Active providers

| Key | Institution | Phase | Scope | Protocol / Engine | Auth | Catalog Size / Discovery | Refresh Strategy | Verified Quirks / Limits |
|---|---|---|---|---|---|---|---|---|
| `ecb` | European Central Bank | 1 (`v0.1.0`) | Full warehouse | SDMX 2.1 (`defusedxml`+`csv`) | None | **215** dataflows (`147 KiB` XML / `12.6 KiB` gzip) + ~30 seed | Full-series replace (`format=csvdata` + `If-Modified-Since` `304`) | Use `/service/dataflow/all` (not `allstubs`) for DSD refs; `HICP` (`4D0`); `FM/D...DFR`; `UNIT_MEASURE` on MNA |
| `boe` | Bank of England | 2 (`v0.2.0`) | Full IADB | Custom IADB CSV | None | No search API; curated seed + `CSVF=TT` titles | Full-series replace | `302 -> ErrorPage.asp` on bad batch code; blank trailing cells; monthly dates need catalog freq |
| `bis` | Bank for International Settlements | 2 (`v0.2.0`) | Cross-CB hub | SDMX v2 (`defusedxml`+`csv`) | None | **29** dataflows (`15 KiB` JSON) | Full-series replace | No `KEY` col; numeric `UNIT_MEASURE=368` resolved via `CL_BIS_UNIT`; `max_age_days >= 14` |
| `bbk` | Deutsche Bundesbank | 2 (`v0.2.0`) | Full warehouse | SDMX 2.1 (`defusedxml`+`csv`) | None | **94** dataflows (`44 KiB` XML) | Full-series replace | `/rest/metadata/dataflow/BBK`; `format=sdmx_csv`; `"."` missing token; pin `Accept-Language: en` |
| `nb` | Norges Bank | 2 (`v0.2.0`) | Full warehouse | SDMX 2.1 (`defusedxml`+`csv`) | None | **24** dataflows (`10 KiB` XML) | Full-series replace | Interleaved code+label `;` CSV; no `KEY`/`TITLE`; NOWA in `SHORT_RATES`, 10Y in `GOVT_GENERIC_RATES` |
| `estat` | Eurostat | 2 (`v0.2.0`) | Full warehouse | SDMX 2.1 (`defusedxml`+`csv`) | None | **8,167** dataflows (**7.08 MiB** — lazy only!) | Full-series replace | Never auto-sync catalog; lowercase dims + `OBS_FLAG`; use `prc_hicp_minr/M.RCH_A.TOTAL.EA` |
| `nbb` | National Bank of Belgium | 2 (`v0.2.0`) | Full warehouse | SDMX 2.1 (`defusedxml`+`csv`) | None | **196** dataflows (`BE2`) at `nsidisseminate-stat.nbb.be/rest` | Full-series replace | Legacy `stat.nbb.be` resets TCP — never use |
| `snb` | Swiss National Bank | 3 (`v0.3.0`) | Full warehouse | Custom Cube REST/CSV | None | Curated cubes + `/dimensions/en` JSON | Full-series replace (`?dimSel=`) | `snbgwdzid` holds `LZ` + `SARON`; `;` CSV + BOM + preamble; `devkum` mixes per-1 & per-100 FX |
| `riksbank` | Sveriges Riksbank | 3 (`v0.3.0`) | Rates & FX | Custom REST JSON | Optional key | **117** SWEA series + separate `/swestr/v1/` | Full-series replace | Anonymous tier rate-limited; `SWESTR` is a separate API; 10Y bond is `SEGVB10YC` |
| `nationalbanken` | Danmarks Nationalbank | 3 (`v0.3.0`) | Full warehouse | StatBank v1 REST | None | **107** `DN*` tables on `api.statbank.dk/v1/` | Full-series replace (`POST /v1/data`) | Must select every variable explicitly; `YYYYMmmDdd` dates; `tableinfo/DNRENTD` is `439 KiB` |
| `bde` | Banco de España | 4 (`v0.4.0`) | Interest-rate tables | BIEST CSV (ISO-8859-15) | None | `catalogo_ti.csv` tables | Full-table replace with `If-Modified-Since` | Spanish month names; `_`/`...` missing tokens; `FUENTE` ends the table |
| `bdp` | Banco de Portugal | 4 (`v0.4.0`) | BPstat domains | JSON-stat 2.0 | None | **63** domains with series | Full-series replace | 1-indexed pagination; dataset codes are scanned live |
| `ons` | UK Office for National Statistics | 5 (`v0.11.0`) | All time series | REST JSON | None | ~**58,800** series, searched live through `cb_describe_dataset` | Full-series replace | Key is `CDID.M`, `.Q` or `.A`; the same code can survive in an abandoned dataset; labour figures are three-month averages |
| `oecd` | OECD | 5 (`v0.11.0`) | Key indicators, consumer prices, earnings and housing starts | SDMX 2.1 (`csv`) | None | `KEI`, `PRICES`, `PRICES2018`, `EARNINGS`, `ACTIVITY`; any other dataset by its full `agency,dataflow,version` | Full-series replace | Trade is in USD billions although `UNIT_MULT` says 0; `Last-Modified` is always 2023-11-08; about 60 downloads an hour |
| `fed` | US Federal Reserve Board | 5 (`v0.12.0`) | H.15 Treasury yields, H.6 money stock | DDP CSV packages | None | 2 packages | Full-series replace | An extent asked for the first time is answered with an empty page until it is prepared, about a minute later; the last 1,000 observations are returned meanwhile |
| `bea` | US Bureau of Economic Analysis | 5 (`v0.12.0`) | National accounts and PCE prices | Sorted text files, HTTP ranges | None | Every NIPA series by code; the register is searchable | Bisection with `If-Range`; `304` on `ETag` | Monthly file is 37 MB; values contain thousands separators |
| `imf` | International Monetary Fund | 6 (`v0.12.0`) | Inflation, growth, trade, debt, reserves and exchange rates worldwide | SDMX 2.1 CSV | None | Full catalog without the frozen `_VINTAGE` editions | Full-series replace | Values are in single units although `SCALE` says 6 or 9; outlook years after `LATEST_ACTUAL_ANNUAL_DATA` are projections and left out; `403` means an unknown dataset or key |

### Behaviour verified on 2026-12-22

- **ECB** often needs 10-45 s to first byte. The provider timeout is 40 s, and a batched `+` request costs no more than a single one.
- **BIS outages** — exact curated policy rates, consumer prices, residential property prices and credit can use [BIS bulk CSV](https://data.bis.org/bulkdownload). The exchange-rate archive exceeds the 16 MiB decoded limit. Exchange rates, wildcard selection and catalog requests still depend on SDMX.
- **NBB maintenance** — the client refuses redirects outside the provider allowlist and reports `provider_unavailable`. A previous cached copy can be served with `stale=true` unless you requested a refresh.
- **BIS** repeats every series note on every row, so `WS_CBPOL/D.JP` decodes to 18.8 MB. Over the cap, the request is repeated with `detail=dataonly`.
- **Alternate publications** — `attributes.fallback` on a series and `fallback` on a comparison row identify the alternate source. These responses never replace primary history in the cache. The same age limits apply. A rate limit does not trigger an alternate request.
- **Keyless CSV** (BIS, Eurostat, Norges Bank, NBB): series keys are rebuilt from the leading dimension columns (`key_layout`).
- **SNB** stopped updating `rendoblid` and `rendoblim` after July 2025. `rendeiduebd` (`D0=CHF,D1=10J`) replaces them; it holds daily values published monthly.
- **Danmarks Nationalbank**: the key policy rate is the certificates of deposit rate (`OIBNAA`). Full daily history takes 20-40 s, so interactive calls return the most recent 500 observations (marked in `attributes.history`) and the background refresher loads the rest. During a StatBank outage the two curated rates can use the [central bank’s official rates](https://www.nationalbanken.dk/en/what-we-do/stable-prices-monetary-policy-and-the-danish-economy/official-interest-rates). These rows list **change dates only**. Check `history` before counting observations or computing daily averages.
- **BIS** serves newer datasets such as `WS_TC` only under a higher version, so requests ask for the latest (`+`).
- **US**: the OECD supplies the core CPI index, its monthly change and the housing starts index. Payroll counts remain unavailable. Core PCE is from the BEA.
- **IMF**: CPI growth equals BIS within rounding for 19 of 31 countries compared over 60 months and often appears a month or two earlier; Australia, the UK, Peru, Japan, Poland and others differ in definition or rounding. Curated only where no other provider covers the country. All 1,751 curated series were read on 2026-12-22. Bhutan’s annual unemployment series now uses Labour Force Statistics (ILO definition). The historical national definition remains available as `imf:WEO:BTN.LUR.A`.
- **OECD**: CPI equals BIS for the US, Canada, Korea and Brazil over 320 months and appears a month or two earlier. India, China and Australia use another definition and stay with BIS. Countries leave `PRICES` for `PRICES2018` one by one, and their old series simply stop. The yearly rates of US core and food inflation end in August 2026, because October 2025 was never surveyed and September 2026 is missing; the core index and its monthly change are curated instead. US employment is the household survey, not the payroll count, which no provider here publishes. Earnings, housing starts and production come a month or two after the national release.
- **Bank of England**: the third character of an IADB code is its frequency (`IUD…` daily, `IUM…`/`LPM…` monthly).
- **Eurostat**: Greece is `EL`; the current euro area is `EA21` in `une_rt_m` and `namq_10_gdp`. It has no UK data after Brexit; `ons` covers the UK.
- **ONS** files a three-month average under its middle month: `2026-09` covers August to October. The range is in `attributes.period_note`. GDP comes from `QNA`, which is updated with the first estimate; `PGDP` stopped in 2018.

## Parked / Out of Scope

| Key | Institution | Reason Parked | Alternative Coverage |
|---|---|---|---|
| `nbp`, `cnb`, `bdi`, `bof`, `oenb`, `mnb` | Poland, Czechia, Italy, Finland, Austria, Hungary | Narrow FX/SOAP/report APIs | ECB (`EXR`) + BIS (`WS_CBPOL`, `WS_XRU`, `WS_LONG_CPI`) |
| `bdf` | Banque de France | 42,803/42,804 datasets have `has_records: false` anonymously | ECB + Eurostat (`FR`) |
| `dnb` | De Nederlandsche Bank | Akamai `403` on web + undocumented APIM key on `api.dnb.nl` | ECB + Eurostat (`NL`) |
