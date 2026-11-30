# Provider Capability Matrix

Implementation scope, adapter family, authentication, catalog size, and live-verified limits (as of **2026-11-30**).

| Key | Institution | Phase | Scope | Protocol / Engine | Auth | Catalog Size / Discovery | Incremental (`updatedAfter`) | Verified Limits / Quirks |
|---|---|---|---|---|---|---|---|---|
| `ecb` | European Central Bank | 1 | Full warehouse | SDMX 2.1 (zero-dep) | None | **215** dataflows (`78 KB` XML) + curated seed | Yes | `dataflow` requires XML Accept (`406` on JSON); use agency `all` or `ECB` |
| `boe` | Bank of England | 2 | Full IADB | Custom IADB CSV | None | No search API; curated seed + `CSVF=TT` titles | No (date window) | `DD/Mon/YYYY` query dates; requires `User-Agent`; `CSVF=TT` includes title header |
| `bbk` | Deutsche Bundesbank | 2 | Full warehouse | SDMX 2.1 (zero-dep) | None | **94** dataflows (`44 KB` XML) | Yes | Metadata at `/rest/metadata/dataflow/BBK`; use `format=sdmx_csv` (`;` delim); `406` on JSON |
| `nb` | Norges Bank | 2 | Full warehouse | SDMX 2.1 (zero-dep) | None | **24** dataflows (`10 KB` XML) | Yes | `format=csv` uses `;` delimiter; trailing dot wildcard on `IR/B.KPRA.SD.` |
| `bis` | Bank for International Settlements | 2 | Cross-CB hub | SDMX v2 (zero-dep) | None | **29** dataflows (`15 KB` JSON) | Yes | Harmonized policy rates (`WS_CBPOL`), CPI, credit, FX across all Europe + UK |
| `estat` | Eurostat | 2 | Full warehouse | SDMX 2.1/3.0 (zero-dep) | None | **8,167** dataflows (**7.08 MB** XML — lazy!) | Yes | Never auto-sync full catalog on startup; `format=SDMX-CSV` |
| `snb` | Swiss National Bank | 3A | Full warehouse | Custom Cube REST/CSV | None | Curated cubes + `/dimensions/en` JSON | No (date window) | `snbgwdzid` holds both `LZ` & `SARON`; `;` CSV with BOM + 2-line preamble |
| `riksbank` | Sveriges Riksbank | 3A | Rates & FX | Custom REST JSON | Optional key | **117** SWEA series + separate `/swestr/v1/` | No (date window) | Anonymous tier rate-limited; `SWESTR` is a separate API; 10Y bond is `SEGVB10YC` |
| `bdf` | Banque de France | 3A | Full warehouse | Opendatasoft v2.1 | Optional key | **42,804** datasets (remote ODS search) | Yes (`where`) | Never sync all 42k locally; `select=metas` invalid in ODSQL |
| `bportugal` | Banco de Portugal | 3A | Full warehouse | Custom BPstat REST | None | Hierarchical `/domains/` → `/datasets/` | No (date window) | JSON-stat 2.0 responses |
| `nationalbanken` | Danmarks Nationalbank | 3A | Full warehouse | StatBank v1 REST | None | `DN*` tables on `api.statbank.dk/v1/` | No (date window) | `nationalbanken.statbank.dk/api/v1` is `404`; use `api.statbank.dk/v1/` |
| `nbp` | Narodowy Bank Polski | 3B | Narrow (FX/gold) | Custom REST JSON | None | Fixed FX tables (A/B/C) & gold | No (367d max) | Adapter chunks >367-day windows |
| `cnb` | Czech National Bank | 3B | Narrow (FX/PRIBOR) | Custom REST JSON | None | Fixed OpenAPI endpoints | No (date window) | `exrates/daily`, `pribor/daily` |
| `bdi` | Banca d'Italia | 3B | Narrow (FX) | Custom REST JSON | None | `/currencies` (212), `/latestRates` (171) | No | Legacy `a2a` SDMX retired (`404`); macro via ECB/BIS |
| `bof` | Bank of Finland | 3B | Narrow (FX) | Custom REST JSON | None | Single `referencerates/v2` endpoint | No | **UTF-16LE without BOM** — must decode explicitly |
| `oenb` | Oesterreichische Nationalbank | 3B | Report XML | Custom ISAweb XML | None | `/content?report=...` | No | Requires both `hierid` and `pos` query params |
| `mnb` | Magyar Nemzeti Bank | 3B | Narrow (FX) | SOAP 1.1/1.2 XML | None | Fixed SOAP FX methods | No | Legacy SOAP; policy rates/macro via BIS |
| `nbb` | National Bank of Belgium | Deferred | Blocked | SDMX / `.Stat` | None | Blocked | — | `stat.nbb.be` resets TCP connections (`Connection reset by peer`) |
| `dnb` | De Nederlandsche Bank | Deferred | Blocked | Azure APIM | Key req. | Blocked | — | `www.dnb.nl` Akamai `403`; `api.dnb.nl` requires undocumented APIM key |
| `bde` | Banco de España | Deferred | Catalog TBD | `bierest` JSON | None | No public catalog endpoint verified | — | Keyless API live (`errNum: 412/404`), needs verified series catalog |
