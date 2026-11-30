# Provider Capability Matrix

Current implementation status, adapter family, authentication requirements, and known limits for each supported/planned provider.

| Key | Institution | Phase | Status | Protocol / Engine | Auth | Catalog Discovery | Incremental Sync (`updatedAfter`) | Known Limits / Notes |
|---|---|---|---|---|---|---|---|---|
| `ecb` | European Central Bank (+ ESRB) | 1 | Planned (next) | SDMX 2.1 (`pysdmx`) | None | Full (`dataflow`/`codelist`) + curated seed | Yes | `dataflow` requires XML Accept header |
| `boe` | Bank of England | 2 | Planned | Custom IADB CSV | None | Curated seed + metadata index (no native search API) | No (date window) | Requires browser-like `User-Agent`; `DD/Mon/YYYY` dates |
| `bbk` | Deutsche Bundesbank | 2 | Planned | SDMX 2.1 (`pysdmx`) | None | Full (`/rest/metadata/dataflow/BBK`) | Yes | Semicolon CSV with BOM + `*_FLAGS` columns |
| `nb` | Norges Bank | 2 | Planned | SDMX 2.1 (`pysdmx`) | None | Full | Yes | Standard SDMX 2.1 |
| `bis` | Bank for International Settlements | 2 | Planned | SDMX v2 (`pysdmx`) | None | Full | Yes | Cross-country harmonized series (`WS_CBPOL`, etc.) |
| `estat` | Eurostat | 2 | Planned | SDMX 2.1 / 3.0 (`pysdmx`) | None | Full | Yes | Very large catalog (~8,900 datasets); lazy sync |
| `snb` | Swiss National Bank | 3A | Planned | Custom Cube REST/CSV | None | Curated cube list + `/dimensions/en` | No (date window) | Semicolon CSV with metadata preamble |
| `riksbank` | Sveriges Riksbank | 3A | Planned | Custom SWEA REST JSON | Optional key | Full (`/swea/v1/Series`) | No (date window) | Anonymous tier rate-limited; free key lifts cap |
| `bdf` | Banque de France | 3A | Planned | Opendatasoft v2.1 | Optional key | Full (ODS catalog search + ODSQL) | Yes (`where`) | 42,800+ datasets; Parquet export available |
| `bportugal` | Banco de Portugal | 3A | Planned | Custom BPstat REST JSON | None | Full (`/domains/`, `/datasets/`) | No (date window) | JSON-stat 2.0 responses |
| `nationalbanken` | Danmarks Nationalbank | 3A | Planned | PxWeb / StatBank v1 | None | Full (`/tables`, `/tableinfo`) | No (date window) | Shared StatBank v1 API |
| `nbp` | Narodowy Bank Polski | 3B | Planned | Custom REST JSON | None | Fixed FX/gold endpoints | No (367d window) | Adapter chunks >367-day date ranges |
| `cnb` | Czech National Bank | 3B | Planned | Custom REST JSON | None | Fixed OpenAPI endpoints | No (date window) | FX & PRIBOR via `api.cnb.cz` |
| `oenb` | Oesterreichische Nationalbank | 3B | Planned | Custom ISAweb XML | None | Report/position catalog | No | Report-based XML queries |
| `bde` | Banco de España | 3B | Planned | Custom `bierest` JSON | None | Curated + REST metadata | No | Strict request header validation (`412` on bare requests) |
| `bdi` | Banca d'Italia | 3B | Planned | Custom REST / BDS | None | Verify current Infostat/BDS routes | TBD | Legacy `a2a` routes retired |
| `nbb` | National Bank of Belgium | 3B | Planned | SDMX / `.Stat` | None | Full (`.Stat` SDMX) | TBD | Strict TLS/WAF client filtering |
| `dnb` | De Nederlandsche Bank | 3B | Planned | Custom APIM REST | Free API key | APIM catalog | TBD | Disabled unless `DNB_API_KEY` is configured |
| `bof` | Bank of Finland | 3B | Planned | PxWeb v1 | None | Full (PxWeb tree) | No | Shared Nordic PxWeb adapter |
| `mnb` | Magyar Nemzeti Bank | 3B | Planned | SOAP XML (FX) | None | Fixed FX endpoints | No | Policy rate/macro also available via `bis` |
