# centralbank-data

Central bank and official economic statistics for Europe and some 190 countries, through one **Python SDK**, **CLI**, and **MCP server**.

Ask for "UK core inflation" or "policy rates across Europe" and get the official series, with its unit, source page, and an honest answer to *how old is this number?* The core needs only `httpx` and `defusedxml`; MCP is an optional extra.

## Quick start

```bash
uv add centralbank-data            # Python SDK and CLI (Python >= 3.11)
uv add "centralbank-data[mcp]"     # plus the MCP server
```

```python
from centralbank_data import CentralBankService

cb = CentralBankService()
cb.search("Germany unemployment rate")[0].id      # estat:une_rt_m:M.SA.TOTAL.PC_ACT.T.DE

rate = cb.get_series("boe:IADB:IUDBEDR", last_n=5)
rate.latest_value, rate.latest_period, rate.unit  # newest value, its date, its unit
rate.freshness, rate.age_days                     # "current", 4

cb.compare_indicators("cpi_yoy", countries=["DE", "FR", "GB"], compare_to="2025-12-31")
```

```bash
cbdata search "UK house prices"
cbdata fetch ecb:FM:D.U2.EUR.4F.KR.DFR.LEV --last-n 5 --format csv
cbdata compare policy_rate --countries ALL --compare-to 2025-12-31
centralbank-data-mcp --transport stdio
```

## What it covers

**17 providers:** European Central Bank, Bank of England, Bank for International Settlements, Deutsche Bundesbank, Banco de España, Banco de Portugal, Eurostat, UK Office for National Statistics, OECD, International Monetary Fund, US Federal Reserve Board, US Bureau of Economic Analysis, Danmarks Nationalbank, Norges Bank, National Bank of Belgium, Sveriges Riksbank, and Swiss National Bank. Any exact series ID works; more than 2,800 headline series for some 190 countries are curated with a clear title, unit, and expected publishing cycle.

**9 cross-country indicators:** `policy_rate`, `overnight_rate`, `gov_yield_10y`, `cpi_yoy`, `unemployment_rate`, `gdp_yoy`, `house_prices_yoy`, `core_cpi_yoy`, and `government_debt`.

**Bank-level supervisory data:** EBA Transparency Exercises and Stress Tests, and the ECB SSM Stress Test (`cbdata banks`).

## How it treats data

- **Age is always visible.** `freshness` is `current`, `overdue`, or `inactive`, judged against each series' publishing cycle. A table its publisher abandoned is never presented as today's value. `stale` is separate: it means our cached copy could not be refreshed.
- **Units travel with values.** Every result carries `unit` and `unit_multiplier`.
- **One failure stays one failure.** Series are requested in batches, a slow publisher falls back to the cached copy, and other countries still answer.
- **Search understands plain English**, including synonyms, adjectives, and tenors: "Swiss inflation", "jobless rate in Spain", "UK 10y gilt". A question about one country is never answered with another, and each hit says which parts of the question it does not cover.
- **Polite by construction.** All traffic passes one module with host allowlists, pacing, a response size cap, and a circuit breaker.

**Limits.** No tick data, forecasts, or historical vintages (revisions replace earlier values). UK unemployment and GDP are not covered: the Office for National Statistics publishes them, and it is not a provider here.

## MCP server

9 read-only tools: `cb_search_series`, `cb_get_series`, `cb_compare_indicators`, `cb_describe_dataset`, `cb_list_providers`, `cb_status`, `cb_search_banks`, `cb_list_bank_metrics`, and `cb_get_bank_facts`. Runs over stdio or Streamable HTTP; see [Permissions](docs/PERMISSIONS.md) for the HTTP security boundary.

## Documentation

- [Architecture and design](docs/DESIGN.md)
- [Provider matrix](docs/PROVIDERS.md) and [warehouse reference](docs/CENTRAL_BANKS.md)
- [Permissions](docs/PERMISSIONS.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

## License

Apache-2.0. See [LICENSE](LICENSE). Each publisher's own terms apply to its data.
