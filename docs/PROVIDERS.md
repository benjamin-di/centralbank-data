# Provider Capability Matrix

Scope, phase, protocol, catalog size, and live-verified limits (as of **2026-11-30**).

## Active 10-Provider Roadmap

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

## Parked / Out of Scope

| Key | Institution | Reason Parked | Alternative Coverage |
|---|---|---|---|
| `nbp`, `cnb`, `bdi`, `bof`, `oenb`, `mnb` | Poland, Czechia, Italy, Finland, Austria, Hungary | Narrow FX/SOAP/report APIs | ECB (`EXR`) + BIS (`WS_CBPOL`, `WS_XRU`, `WS_LONG_CPI`) |
| `bdf` | Banque de France | 42,803/42,804 datasets have `has_records: false` anonymously | ECB + Eurostat (`FR`) |
| `bportugal`, `bde` | Portugal, Spain | Eurozone NCBs; no downstream demand yet (`bde` has `catalogo_be.csv`) | ECB + Eurostat (`PT`, `ES`) |
| `dnb` | De Nederlandsche Bank | Akamai `403` on web + undocumented APIM key on `api.dnb.nl` | ECB + Eurostat (`NL`) |
