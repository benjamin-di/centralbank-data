"""Canonical cross-bank macro indicators and as-of alignment.

Every member must also be a curated series in provider_definitions, which supplies its expected
publishing cycle; tests enforce this.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from centralbank_data.countries import ISO3, country_name
from centralbank_data.freshness import inactive_after_days
from centralbank_data.models import Observation
from centralbank_data.providers.registry import load_provider_configs


@dataclass(frozen=True, slots=True)
class IndicatorMember:
    provider: str
    series_id: str
    unit: str
    notes: str = ""
    country: str = ""
    frequency: str = "D"
    default_member: bool = True


@dataclass(frozen=True, slots=True)
class IndicatorDef:
    key: str
    name: str
    unit: str
    description: str
    # True: the value stays in force until changed or next quoted (rates, yields).
    # False: the value describes one finished period (inflation, GDP).
    step_fill: bool
    members: tuple[IndicatorMember, ...]


def _member(
    country: str,
    series_id: str,
    notes: str,
    *,
    unit: str,
    freq: str = "D",
    default: bool = True,
) -> IndicatorMember:
    return IndicatorMember(
        series_id.split(":", 1)[0], series_id, unit, notes, country, freq, default
    )


def _family(
    template: str,
    countries: str,
    notes: str,
    *,
    unit: str,
    freq: str,
    defaults: str = "",
    codes: dict[str, str] | None = None,
) -> tuple[IndicatorMember, ...]:
    """Build one member per country from a series-id template (`codes` overrides the area code)."""
    wanted = defaults.split()
    return tuple(
        _member(
            iso,
            template.format(code=(codes or {}).get(iso, iso)),
            f"{country_name(iso)} {notes}",
            unit=unit,
            freq=freq,
            default=iso in wanted,
        )
        for iso in countries.split()
    )


_IMF_SEEDS = frozenset(
    f"imf:{s.dataset}:{s.key}" for s in load_provider_configs()["imf"].seed_series
)


def _imf(
    dataset: str, rest: str, notes: str, *, unit: str, freq: str
) -> tuple[IndicatorMember, ...]:
    """Build a member for every country the IMF definitions list for this measure."""
    listed = [iso for iso, code in ISO3.items() if f"imf:{dataset}:{code}.{rest}" in _IMF_SEEDS]
    return _family(
        f"imf:{dataset}:{{code}}.{rest}",
        " ".join(listed),
        notes,
        unit=unit,
        freq=freq,
        codes=ISO3,
    )


# Non-European central banks and national CPIs that BIS republishes on schedule.
_BIS_POLICY = "US JP CN AU BR CA CL CO HK ID KR KW MK MX MY NZ PE RS RU SA TH TR ZA"
_BIS_CPI = "JP CN AU CL CO DZ HK ID IL IN MK MX MY NZ PE PH RS RU SA SG TH TR ZA"

_POLICY_RATE = (
    _member("EA", "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV", "Deposit Facility Rate", unit="PCPA"),
    _member("GB", "boe:IADB:IUDBEDR", "Official Bank Rate", unit="PCPA"),
    _member("CH", "snb:snbgwdzid:D0=LZ", "SNB Policy Rate", unit="PCPA"),
    _member("SE", "riksbank:SWEA:SECBREPOEFF", "Riksbank Policy Rate", unit="PCPA", freq="B"),
    _member("NO", "nb:IR:B.KPRA.SD.R", "Norges Bank Key Policy Rate", unit="PCPA", freq="B"),
    _member(
        "DK",
        "nationalbanken:DNRENTD:INSTRUMENT=OIBNAA,LAND=DK,OPGOER=E",
        "Danmarks Nationalbank Certificates of Deposit Rate",
        unit="PCPA",
    ),
    _member("EA", "bis:WS_CBPOL:D.XM", "BIS Euro Area policy rate", unit="PCPA"),
    _member("PL", "bis:WS_CBPOL:D.PL", "NBP reference rate (BIS)", unit="PCPA", default=False),
    _member("CZ", "bis:WS_CBPOL:D.CZ", "CNB 2W repo rate (BIS)", unit="PCPA", default=False),
    _member("HU", "bis:WS_CBPOL:D.HU", "MNB base rate (BIS)", unit="PCPA", default=False),
    _member("RO", "bis:WS_CBPOL:D.RO", "BNR policy rate (BIS)", unit="PCPA", default=False),
    _member("IS", "bis:WS_CBPOL:D.IS", "Iceland policy rate (BIS)", unit="PCPA", default=False),
    *_family("bis:WS_CBPOL:D.{code}", _BIS_POLICY, "policy rate (BIS)", unit="PCPA", freq="D"),
    *_imf("MFS_IR", "MFS166_RT_PT_A_PT.M", "policy rate (IMF, monthly)", unit="PCPA", freq="M"),
)

_OVERNIGHT_RATE = (
    _member("EA", "ecb:EST:B.EU000A2X2A25.WT", "€STR", unit="PCPA", freq="B"),
    _member("GB", "boe:IADB:IUDSOIA", "SONIA", unit="PCPA"),
    _member("CH", "snb:snbgwdzid:D0=SARON", "SARON", unit="PCPA"),
    _member("SE", "riksbank:SWESTR:SWESTR", "SWESTR", unit="PCPA", freq="B"),
    _member("NO", "nb:SHORT_RATES:B.NOWA.ON.R", "NOWA", unit="PCPA", freq="B"),
)

_GOV_YIELD_10Y = (
    _member(
        "EA",
        "ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y",
        "Euro Area AAA 10Y",
        unit="PCPA",
        freq="B",
    ),
    _member("GB", "boe:IADB:IUDMNPY", "UK 10Y par gilt yield", unit="PCPA"),
    _member(
        "DE",
        "bbk:BBSIS:D.I.ZAR.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A",
        "Germany 10Y Bund Svensson yield",
        unit="PCPA",
    ),
    _member("SE", "riksbank:SWEA:SEGVB10YC", "Sweden 10Y government bond", unit="PCPA", freq="B"),
    _member(
        "NO",
        "nb:GOVT_GENERIC_RATES:B.10Y.GBON",
        "Norway 10Y government bond",
        unit="PCPA",
        freq="B",
    ),
    _member("PT", "bdp:26:12099459", "Portugal 10Y Treasury bond yield (daily)", unit="PCPA"),
    _member("ES", "bde:ti_1_3:D_G0B1F0ZP", "Spain 10Y government bond (daily)", unit="PCPA"),
    # One canonical source per country: no monthly ES/PT duplicates.
    _member(
        "CH",
        "snb:rendeiduebd:D0=CHF,D1=10J",
        "Switzerland 10Y Confederation bond (daily, published monthly)",
        unit="PCPA",
        default=False,
    ),
    *_family(
        "ecb:IRS:M.{code}.L.L40.CI.0000.EUR.N.Z",
        "FR IT IE GR NL AT BE FI CY",
        "10Y government yield (ECB IRS monthly avg)",
        unit="PCPA",
        freq="M",
    ),
    _member(
        "US",
        "fed:H15:RIFLGFCY10_N.B",
        "United States 10Y Treasury constant maturity (Federal Reserve)",
        unit="PCPA",
        freq="B",
        default=False,
    ),
    *_family(
        "oecd:KEI:{code}.M.IRLT.PA._Z._Z._Z",
        "JP CA AU NZ KR CN IN BR MX CL CO IL ZA",
        "10Y government yield (OECD monthly avg)",
        unit="PCPA",
        freq="M",
        codes=ISO3,
    ),
    _member(
        "PL",
        "ecb:IRS:M.PL.L.L40.CI.0000.PLN.N.Z",
        "Poland 10Y government yield (ECB IRS monthly avg)",
        unit="PCPA",
        freq="M",
        default=False,
    ),
    _member(
        "CZ",
        "ecb:IRS:M.CZ.L.L40.CI.0000.CZK.N.Z",
        "Czech Republic 10Y government yield (ECB IRS monthly avg)",
        unit="PCPA",
        freq="M",
        default=False,
    ),
    _member(
        "HU",
        "ecb:IRS:M.HU.L.L40.CI.0000.HUF.N.Z",
        "Hungary 10Y government yield (ECB IRS monthly avg)",
        unit="PCPA",
        freq="M",
        default=False,
    ),
)

_CPI_YOY = (
    _member("EA", "ecb:HICP:M.U2.N.000000.4D0.ANR", "Euro Area HICP YoY", unit="PCCH", freq="M"),
    _member(
        "EA",
        "estat:prc_hicp_minr:M.RCH_A.TOTAL.EA",
        "Eurostat EA HICP YoY",
        unit="PCCH",
        freq="M",
    ),
    _member("CH", "snb:plkopr:D0=VVP", "Switzerland CPI YoY", unit="PCCH", freq="M"),
    _member("GB", "ons:MM23:D7G7.M", "United Kingdom CPI YoY (ONS)", unit="PCCH", freq="M"),
    *_family(
        "bis:WS_LONG_CPI:M.{code}.771",
        _BIS_CPI,
        "national CPI YoY (BIS)",
        unit="PCCH",
        freq="M",
    ),
    *_family(
        "oecd:KEI:{code}.M.CP.GR._Z._Z.GY",
        "US CA KR BR",
        "national CPI YoY (OECD)",
        unit="PCCH",
        freq="M",
        codes=ISO3,
    ),
    _member(
        "NO",
        "estat:prc_hicp_minr:M.RCH_A.TOTAL.NO",
        "Norway HICP YoY (Eurostat)",
        unit="PCCH",
        freq="M",
    ),
    *_family(
        "ecb:HICP:M.{code}.N.000000.4D0.ANR",
        "DE FR IT ES SE DK PT IE GR NL AT BE FI PL CZ HU CY BG EE HR LT LU LV MT RO SI SK",
        "HICP YoY",
        unit="PCCH",
        freq="M",
        defaults="DE FR IT ES SE DK",
    ),
    *_imf("CPI", "CPI._T.YOY_PCH_PA_PT.M", "national CPI YoY (IMF)", unit="PCCH", freq="M"),
)

_EUROSTAT_AREAS = (
    "EA DE FR IT ES CH SE NO DK NL AT BE FI IE PT GR PL CZ HU CY BG EE HR IS LT LU LV MK MT RO "
    "SI SK TR"
)
_EUROSTAT_CODES = {"EA": "EA21", "GR": "EL"}
_DEBT_CODES = {"EA": "EA21", "GR": "EL"}
_CORE_COUNTRIES = "EA DE FR IT ES CH SE NO DK"

_UNEMPLOYMENT = (
    *_family(
        "estat:une_rt_m:M.SA.TOTAL.PC_ACT.T.{code}",
        f"{_EUROSTAT_AREAS} JP",
        "unemployment rate",
        unit="PC_ACT",
        freq="M",
        defaults=_CORE_COUNTRIES,
        codes=_EUROSTAT_CODES,
    ),
    *_family(
        "oecd:KEI:{code}.M.UNEMP.PT_LF._T.Y._Z",
        "US CA AU KR MX CL CO IL",
        "unemployment rate (OECD)",
        unit="PC_ACT",
        freq="M",
        codes=ISO3,
    ),
    _member(
        "GB",
        "ons:LMS:MGSX.M",
        "United Kingdom unemployment rate (ONS, three-month average centred on the month)",
        unit="PC_ACT",
        freq="M",
    ),
    *_imf("LS", "U.PT.Q", "unemployment rate (IMF, quarterly)", unit="PC_ACT", freq="Q"),
    *_imf(
        "LS",
        "U.PT.A",
        "unemployment rate (IMF Labour Force Statistics, annual, ILO)",
        unit="PC_ACT",
        freq="A",
    ),
    *_imf("WEO", "LUR.A", "unemployment rate (IMF, annual average)", unit="PC_ACT", freq="A"),
)

_GDP_YOY = (
    *_family(
        "estat:namq_10_gdp:Q.CLV_PCH_SM.SCA.B1GQ.{code}",
        f"{_EUROSTAT_AREAS} RS",
        "real GDP YoY",
        unit="PCCH",
        freq="Q",
        defaults=_CORE_COUNTRIES,
        codes=_EUROSTAT_CODES,
    ),
    *_family(
        "oecd:KEI:{code}.Q.B1GQ_Q.GR._T.Y.GY",
        "US JP CA AU NZ KR CN IN BR MX ID CL CO IL ZA",
        "real GDP YoY (OECD)",
        unit="PCCH",
        freq="Q",
        codes=ISO3,
    ),
    _member("GB", "ons:QNA:IHYR.Q", "United Kingdom real GDP YoY (ONS)", unit="PCCH", freq="Q"),
    *_imf("WEO", "NGDP_RPCH.A", "real GDP growth (IMF, annual)", unit="PCCH", freq="A"),
)

_HOUSE_PRICES_YOY = _family(
    "bis:WS_SPP:Q.{code}.N.771",
    "EA GB DE FR IT ES CH SE NO DK NL AT BE FI IE PT GR PL CZ HU CY BG EE HR IS LT LU LV MK MT RO "
    "RS SI SK TR US AU BR CA CL CN CO HK ID IL IN KR MA MX MY NZ PE PH RU SG TH ZA",
    "nominal residential property prices YoY",
    unit="PCCH",
    freq="Q",
    defaults=f"{_CORE_COUNTRIES} GB",
    codes={"EA": "XM"},
)

_CORE_CPI_YOY = (
    _member(
        "EA", "ecb:HICP:M.U2.N.XEF000.4D0.ANR", "Euro Area core HICP YoY", unit="PCCH", freq="M"
    ),
    _member("GB", "ons:MM23:DKO8.M", "United Kingdom core CPI YoY (ONS)", unit="PCCH", freq="M"),
    *_family(
        "ecb:HICP:M.{code}.N.XEF000.4D0.ANR",
        "DE FR IT ES SE DK PT IE GR NL AT BE FI PL CZ HU CY BG EE HR LT LU LV MT RO SI SK",
        "core HICP YoY",
        unit="PCCH",
        freq="M",
        defaults="DE FR IT ES SE DK",
    ),
    *_family(
        "oecd:PRICES2018:{code}.M.N.CPI.PA._TXCP01_NRG.N.GY",
        "JP CA MX CL TR",
        "core CPI YoY (OECD)",
        unit="PCCH",
        freq="M",
        codes=ISO3,
    ),
    *_family(
        "oecd:PRICES:{code}.M.N.CPI.PA._TXCP01_NRG.N.GY",
        "AU KR CO IL",
        "core CPI YoY (OECD)",
        unit="PCCH",
        freq="M",
        codes=ISO3,
    ),
)

_GOVERNMENT_DEBT = (
    *_family(
        "estat:gov_10q_ggdebt:Q.GD.S13.PC_GDP.{code}",
        "EA DE FR IT ES SE NO DK NL AT BE FI IE PT GR PL CZ HU CY BG EE HR LT LU LV MT RO SI SK",
        "general government gross debt",
        unit="PC_GDP",
        freq="Q",
        defaults="EA DE FR IT ES SE DK",
        codes=_DEBT_CODES,
    ),
    *_family(
        "bis:WS_TC:Q.{code}.G.A.N.770.A",
        "GB US JP CA AU NZ CN IN BR MX ID CL CO HK IL MY RU SA SG TH ZA CH TR",
        "credit to general government at nominal value (BIS)",
        unit="PC_GDP",
        freq="Q",
        defaults="GB",
    ),
    *_imf("WEO", "GGXWDG_NGDP.A", "general government gross debt (IMF)", unit="PC_GDP", freq="A"),
)


def _define(
    key: str,
    name: str,
    unit: str,
    description: str,
    members: tuple[IndicatorMember, ...],
    *,
    step_fill: bool,
) -> IndicatorDef:
    return IndicatorDef(key, name, unit, description, step_fill, members)


CANONICAL_INDICATORS: dict[str, IndicatorDef] = {
    d.key: d
    for d in (
        _define(
            "policy_rate",
            "Central Bank Policy Rate",
            "PCPA",
            "Headline central bank policy rate (% per annum) in force on the as_of date.",
            _POLICY_RATE,
            step_fill=True,
        ),
        _define(
            "overnight_rate",
            "Overnight Risk-Free Benchmark Rate",
            "PCPA",
            "Official overnight money-market benchmark rate (% per annum).",
            _OVERNIGHT_RATE,
            step_fill=True,
        ),
        _define(
            "gov_yield_10y",
            "10-Year Sovereign Government Bond Yield",
            "PCPA",
            "10-year benchmark sovereign yield (% per annum). Default set uses daily national "
            "series; pass countries=[...] or ['ALL'] to include monthly ECB IRS sovereigns.",
            _GOV_YIELD_10Y,
            step_fill=True,
        ),
        _define(
            "cpi_yoy",
            "Headline Consumer Price Inflation (YoY)",
            "PCCH",
            "Annual rate of change of headline inflation (%): HICP, or national CPI where "
            "a country has no HICP.",
            _CPI_YOY,
            step_fill=False,
        ),
        _define(
            "unemployment_rate",
            "Unemployment Rate",
            "PC_ACT",
            "Seasonally adjusted unemployment, % of labour force (Eurostat; OECD outside "
            "Europe; ONS for the UK, as three-month averages).",
            _UNEMPLOYMENT,
            step_fill=False,
        ),
        _define(
            "gdp_yoy",
            "Real GDP Growth (YoY)",
            "PCCH",
            "Real GDP, % change on the same quarter of the previous year (Eurostat; ONS "
            "for the UK).",
            _GDP_YOY,
            step_fill=False,
        ),
        _define(
            "house_prices_yoy",
            "Residential Property Prices (YoY)",
            "PCCH",
            "Nominal residential property prices, % change on a year earlier (BIS).",
            _HOUSE_PRICES_YOY,
            step_fill=False,
        ),
        _define(
            "core_cpi_yoy",
            "Core Consumer Price Inflation (YoY)",
            "PCCH",
            "Inflation without energy and food, % on a year earlier. HICP and the UK's ONS also "
            "leave out alcohol and tobacco; the OECD figures elsewhere keep them. No US coverage.",
            _CORE_CPI_YOY,
            step_fill=False,
        ),
        _define(
            "government_debt",
            "Government Debt",
            "PC_GDP",
            "General government gross debt, % of GDP (Eurostat Maastricht debt; BIS credit to "
            "general government at nominal value outside the EU).",
            _GOVERNMENT_DEBT,
            step_fill=False,
        ),
    )
}


def align_as_of(
    observations: tuple[Observation, ...],
    as_of: datetime.date,
) -> Observation | None:
    """Return the latest non-null observation dated on or before `as_of`."""
    for obs in reversed(observations):
        if obs.value is not None and obs.date <= as_of:
            return obs
    return None


def within_carry_limit(
    observation: Observation, as_of: datetime.date, max_age_days: int | None
) -> bool:
    """Whether an observation still speaks for `as_of`, or its series had already ended."""
    if max_age_days is None:
        return True
    return (as_of - observation.date).days <= inactive_after_days(max_age_days)
