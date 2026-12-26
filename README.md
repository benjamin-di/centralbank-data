# centralbank-data

Search **3,000+ official economic series from 17 providers** by name. Compare countries and check each figure's source, unit and reporting period in Python, the CLI or an MCP client. No API key needed for these examples.

[PyPI](https://pypi.org/project/centralbank-data/) · [Python](#python) · [Compare countries](#compare-countries) · [Coverage](#coverage) · [MCP setup](#mcp-server)

## Quick start

With Python 3.11 or later, install the package and search the local catalog.

```bash
pip install centralbank-data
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

How have the ECB deposit facility rate and the Bank of England Bank Rate changed since the end of 2025?

```bash
cbdata compare policy_rate --countries EA,GB --providers ecb,boe --compare-to 2025-12-31
```

Changes are in percentage points. Check each row's date and any provider errors before comparing results.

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

Install the optional server.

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
