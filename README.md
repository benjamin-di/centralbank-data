# centralbank-data

Search **3,000+ economic series from 17 official providers** by name. Compare countries across sources in Python, the CLI or an MCP client. Check each figure’s unit, reporting period and freshness.

[Quick start](#quick-start) · [Python](#python) · [Coverage](#coverage) · [MCP setup](#mcp-server) · [PyPI](https://pypi.org/project/centralbank-data/)

**Who cut rates faster in 2025?** By June, the European Central Bank had cut rates by **100 basis points**, twice the Bank of England’s **50**. By year-end, both had cut by 100 basis points.

[![Cumulative rate cuts in 2025. The ECB deposit rate fell from 3.00% to 2.00% by June and UK Bank Rate fell from 4.75% to 3.75% by December.](https://raw.githubusercontent.com/benjamin-di/centralbank-data/main/examples/policy-rates-2025.png)](https://github.com/benjamin-di/centralbank-data/blob/main/examples/policy-rates-2025.ipynb)

**[Run in Colab](https://colab.research.google.com/github/benjamin-di/centralbank-data/blob/main/examples/policy-rates-2025.ipynb)** · [Read the notebook with saved results](https://github.com/benjamin-di/centralbank-data/blob/main/examples/policy-rates-2025.ipynb)

## Quick start

Reproduce the June comparison with Python 3.11 or later. No API key is needed.

```bash
pip install centralbank-data
cbdata compare policy_rate --countries EA,GB --providers ecb,boe --compare-to 2024-12-31 --as-of 2025-06-30
```

Read `change` in percentage points. The ECB deposit rate fell from 3.00% to 2.00% (`-1`) and UK Bank Rate from 4.75% to 4.25% (`-0.5`). The provider filter selects the two central banks directly, so each rate appears once. [Check the year-end result](#compare-countries).

### Find a series by name

Search the local catalog without contacting a provider.

```bash
cbdata search "UK unemployment rate" --limit 1
```

```text
[series ] ons:LMS:MGSX.M  —  UK unemployment rate (aged 16 and over, three-month average)
```

Fetch the latest observation from the UK Office for National Statistics (ONS).

```bash
cbdata fetch ons:LMS:MGSX.M --last-n 1 --format json
```

**Why check the period?** The [ONS series](https://www.ons.gov.uk/employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms) labels its **August–October 2026** average `2026-09`. The `period_note` field explains the reporting window.

## Python

Fetch 12 observations and inspect the latest figure.

```python
from centralbank_data import CentralBankService

cb = CentralBankService()
try:
    data = cb.get_series("ons:LMS:MGSX.M", last_n=12)
    print(data.latest_period, data.latest_value, data.unit_label, data.freshness)
    if note := data.attributes.get("period_note"):
        print(note)
    print(data.source_url)
finally:
    cb.close()
```

Sample output from 26 December 2026

```text
2026-09 4.7 percent of the labour force current
Three-month averages filed under the middle month: 2026-09 covers 2026 AUG-OCT.
https://www.ons.gov.uk/employmentandlabourmarket/peoplenotinwork/unemployment/timeseries/mgsx/lms
```

To find another series, call `cb.search("UK core inflation")` before closing the service. Check each hit's `title` and `not_covered` before choosing an ID. Install pandas separately to use `data.to_pandas()`.

## Compare countries

Move the cutoff to 31 December to check whether the gap closed.

```bash
cbdata compare policy_rate --countries EA,GB --providers ecb,boe --compare-to 2024-12-31 --as-of 2025-12-31
```

Both rows should show `change=-1` (one percentage point). Read `as_of` for the closing rate in 2025. The `latest` field follows new releases. For scripts, add `--format json` and check `status`. A `partial` result keeps the successful rows and lists errors alongside them. If every retrieval fails, the CLI still prints the rows and exits with code 1. Check `not_covered` and each row’s dates, freshness and source before using the values.

## Coverage

**9 cross-country indicators:** availability varies by country.

| Subject | Names for `cbdata compare` |
| --- | --- |
| Rates and yields | `policy_rate`, `overnight_rate`, `gov_yield_10y` |
| Prices | `cpi_yoy`, `core_cpi_yoy`, `house_prices_yoy` |
| Economy and public finances | `unemployment_rate`, `gdp_yoy`, `government_debt` |

<details>
<summary>All providers</summary>

**17 providers:**

- **International** — Bank for International Settlements, International Monetary Fund, OECD
- **Euro area and EU** — European Central Bank, Eurostat, Deutsche Bundesbank, Banco de España, Banco de Portugal, National Bank of Belgium
- **UK and US** — Bank of England, UK Office for National Statistics, US Federal Reserve Board, US Bureau of Economic Analysis
- **Nordic countries and Switzerland** — Danmarks Nationalbank, Norges Bank, Sveriges Riksbank, Swiss National Bank

</details>

Fetch additional series by ID where the [provider supports them](https://github.com/benjamin-di/centralbank-data/blob/main/docs/PROVIDERS.md). For bank-level EBA transparency data and EBA or ECB stress tests, use `cbdata banks`.

**Data limits.** `freshness` checks the latest observation against the publication schedule (`current`, `overdue`, `inactive` or `unknown`). `stale` flags a cached copy served after a failed refresh. Revisions replace earlier values, so historical comparisons use today's data. No release vintages, forecasts or tick data.

## MCP server

<!-- mcp-name: io.github.benjamin-di/centralbank-data -->

For clients that support MCP Registry runtime arguments, the [server manifest](https://github.com/benjamin-di/centralbank-data/blob/main/server.json) runs `centralbank-data` with the optional `[mcp]` dependencies through [uvx](https://docs.astral.sh/uv/).

For manual setup, install the server in the Python environment your client uses.

```bash
pip install "centralbank-data[mcp]"
```

For clients using `mcpServers`, add this stdio configuration. Substitute the full executable path if needed.

```json
{
  "mcpServers": {
    "centralbank-data": {
      "command": "centralbank-data-mcp",
      "args": ["--transport", "stdio"]
    }
  }
}
```

To skip the separate install or use a client that ignores registry arguments, use `uvx` directly. Set `command` to `uvx` and `args` to `["--from", "centralbank-data[mcp]", "centralbank-data-mcp", "--transport", "stdio"]`.

Try asking *“What is the latest UK core inflation rate? Which items does it exclude? Include the month and link to the source.”*

<details>
<summary>9 read-only tools</summary>

- **Series** — `cb_search_series`, `cb_get_series`, `cb_compare_indicators`
- **Discovery** — `cb_list_providers`, `cb_describe_dataset`, `cb_status`
- **Banks** — `cb_search_banks`, `cb_list_bank_metrics`, `cb_get_bank_facts`

</details>

For Streamable HTTP, see [permissions and authentication](https://github.com/benjamin-di/centralbank-data/blob/main/docs/PERMISSIONS.md).

## Project

[Design](https://github.com/benjamin-di/centralbank-data/blob/main/docs/DESIGN.md) · [Warehouse reference](https://github.com/benjamin-di/centralbank-data/blob/main/docs/CENTRAL_BANKS.md) · [Changelog](https://github.com/benjamin-di/centralbank-data/blob/main/CHANGELOG.md) · [Contributing](https://github.com/benjamin-di/centralbank-data/blob/main/CONTRIBUTING.md) · [Security](https://github.com/benjamin-di/centralbank-data/blob/main/SECURITY.md)

[Apache-2.0](https://github.com/benjamin-di/centralbank-data/blob/main/LICENSE) covers the code. Each publisher's terms apply to its data.
