"""Canonical cross-bank macro indicator definitions and step/forward-fill alignment."""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from centralbank_data.models import Observation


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
    step_fill: bool
    members: tuple[IndicatorMember, ...]


CANONICAL_INDICATORS: dict[str, IndicatorDef] = {
    "policy_rate": IndicatorDef(
        key="policy_rate",
        name="Central Bank Policy Rate",
        unit="PCPA",
        description=(
            "Headline central bank policy rate (% per annum), step/forward-filled to as_of date."
        ),
        step_fill=True,
        members=(
            IndicatorMember(
                "ecb",
                "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV",
                "PCPA",
                "Deposit Facility Rate",
                country="EA",
                frequency="D",
            ),
            IndicatorMember(
                "boe",
                "boe:IADB:IUDBEDR",
                "PCPA",
                "Official Bank Rate",
                country="GB",
                frequency="D",
            ),
            IndicatorMember(
                "snb",
                "snb:snbgwdzid:D0=LZ",
                "PCPA",
                "SNB Policy Rate",
                country="CH",
                frequency="D",
            ),
            IndicatorMember(
                "riksbank",
                "riksbank:SWEA:SECBREPOEFF",
                "PCPA",
                "Riksbank Policy Rate",
                country="SE",
                frequency="B",
            ),
            IndicatorMember(
                "nb",
                "nb:IR:B.KPRA.SD.R",
                "PCPA",
                "Norges Bank Key Policy Rate",
                country="NO",
                frequency="B",
            ),
            IndicatorMember(
                "nationalbanken",
                "nationalbanken:DNRENTD:INSTRUMENT=ODKNAA,LAND=DK,OPGOER=E",
                "PCPA",
                "Danmarks Nationalbank Official Discount Rate",
                country="DK",
                frequency="D",
            ),
            IndicatorMember(
                "bis",
                "bis:WS_CBPOL:D.XM",
                "PCPA",
                "BIS Euro Area policy rate",
                country="EA",
                frequency="D",
            ),
            # Extended European central bank policy rates (selected via countries=[...] or ["ALL"])
            IndicatorMember(
                "bis",
                "bis:WS_CBPOL:D.PL",
                "PCPA",
                "NBP Poland reference rate (BIS)",
                country="PL",
                frequency="D",
                default_member=False,
            ),
            IndicatorMember(
                "bis",
                "bis:WS_CBPOL:D.CZ",
                "PCPA",
                "CNB Czech Republic 2W repo rate (BIS)",
                country="CZ",
                frequency="D",
                default_member=False,
            ),
            IndicatorMember(
                "bis",
                "bis:WS_CBPOL:D.HU",
                "PCPA",
                "MNB Hungary base rate (BIS)",
                country="HU",
                frequency="D",
                default_member=False,
            ),
            IndicatorMember(
                "bis",
                "bis:WS_CBPOL:D.RO",
                "PCPA",
                "BNR Romania policy rate (BIS)",
                country="RO",
                frequency="D",
                default_member=False,
            ),
            IndicatorMember(
                "bis",
                "bis:WS_CBPOL:D.IS",
                "PCPA",
                "Central Bank of Iceland policy rate (BIS)",
                country="IS",
                frequency="D",
                default_member=False,
            ),
        ),
    ),
    "overnight_rate": IndicatorDef(
        key="overnight_rate",
        name="Overnight Risk-Free Benchmark Rate",
        unit="PCPA",
        description="Official overnight money-market benchmark rate (% per annum).",
        step_fill=True,
        members=(
            IndicatorMember(
                "ecb",
                "ecb:EST:B.EU000A2X2A25.WT",
                "PCPA",
                "€STR",
                country="EA",
                frequency="B",
            ),
            IndicatorMember(
                "boe",
                "boe:IADB:IUDSOIA",
                "PCPA",
                "SONIA",
                country="GB",
                frequency="D",
            ),
            IndicatorMember(
                "snb",
                "snb:snbgwdzid:D0=SARON",
                "PCPA",
                "SARON",
                country="CH",
                frequency="D",
            ),
            IndicatorMember(
                "riksbank",
                "riksbank:SWESTR:SWESTR",
                "PCPA",
                "SWESTR",
                country="SE",
                frequency="B",
            ),
            IndicatorMember(
                "nb",
                "nb:SHORT_RATES:B.NOWA.ON.R",
                "PCPA",
                "NOWA",
                country="NO",
                frequency="B",
            ),
        ),
    ),
    "gov_yield_10y": IndicatorDef(
        key="gov_yield_10y",
        name="10-Year Sovereign Government Bond Yield",
        unit="PCPA",
        description=(
            "10-year benchmark sovereign yield (% per annum). Default set uses daily national "
            "series; pass countries=[...] or ['ALL'] to include monthly ECB IRS sovereigns."
        ),
        step_fill=True,
        members=(
            IndicatorMember(
                "ecb",
                "ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y",
                "PCPA",
                "Euro Area AAA 10Y",
                country="EA",
                frequency="B",
            ),
            IndicatorMember(
                "boe",
                "boe:IADB:IUDMNPY",
                "PCPA",
                "UK 10Y par gilt yield",
                country="GB",
                frequency="D",
            ),
            IndicatorMember(
                "bbk",
                "bbk:BBSIS:D.I.ZAR.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A",
                "PCPA",
                "Germany 10Y Bund Svensson yield",
                country="DE",
                frequency="D",
            ),
            IndicatorMember(
                "riksbank",
                "riksbank:SWEA:SEGVB10YC",
                "PCPA",
                "Sweden 10Y Gov Bond",
                country="SE",
                frequency="B",
            ),
            IndicatorMember(
                "nb",
                "nb:GOVT_GENERIC_RATES:B.10Y.GBON",
                "PCPA",
                "Norway 10Y government bond",
                country="NO",
                frequency="B",
            ),
            IndicatorMember(
                "bdp",
                "bdp:26:12099459",
                "PCPA",
                "Portugal 10Y Treasury bond yield (daily)",
                country="PT",
                frequency="D",
            ),
            IndicatorMember(
                "bde",
                "bde:ti_1_3:D_G0B1F0ZP",
                "PCPA",
                "Spain 10Y government bond yield (daily)",
                country="ES",
                frequency="D",
            ),
            # Extended European sovereigns (one canonical source per country; no ES/PT duplicates)
            IndicatorMember(
                "snb",
                "snb:rendoblid:D0=10J0",
                "PCPA",
                "Switzerland 10Y Confederation bond yield (daily)",
                country="CH",
                frequency="D",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.FR.L.L40.CI.0000.EUR.N.Z",
                "PCPA",
                "France 10Y gov yield (ECB IRS monthly avg)",
                country="FR",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.IT.L.L40.CI.0000.EUR.N.Z",
                "PCPA",
                "Italy 10Y gov yield (ECB IRS monthly avg)",
                country="IT",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.IE.L.L40.CI.0000.EUR.N.Z",
                "PCPA",
                "Ireland 10Y gov yield (ECB IRS monthly avg)",
                country="IE",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.GR.L.L40.CI.0000.EUR.N.Z",
                "PCPA",
                "Greece 10Y gov yield (ECB IRS monthly avg)",
                country="GR",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.NL.L.L40.CI.0000.EUR.N.Z",
                "PCPA",
                "Netherlands 10Y gov yield (ECB IRS monthly avg)",
                country="NL",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.AT.L.L40.CI.0000.EUR.N.Z",
                "PCPA",
                "Austria 10Y gov yield (ECB IRS monthly avg)",
                country="AT",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.PL.L.L40.CI.0000.PLN.N.Z",
                "PCPA",
                "Poland 10Y gov yield (ECB IRS monthly avg)",
                country="PL",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.CZ.L.L40.CI.0000.CZK.N.Z",
                "PCPA",
                "Czech Republic 10Y gov yield (ECB IRS monthly avg)",
                country="CZ",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.HU.L.L40.CI.0000.HUF.N.Z",
                "PCPA",
                "Hungary 10Y gov yield (ECB IRS monthly avg)",
                country="HU",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:IRS:M.CY.L.L40.CI.0000.EUR.N.Z",
                "PCPA",
                "Cyprus 10Y gov yield (ECB IRS monthly avg)",
                country="CY",
                frequency="M",
                default_member=False,
            ),
        ),
    ),
    "cpi_yoy": IndicatorDef(
        key="cpi_yoy",
        name="Headline Consumer Price Inflation (YoY)",
        unit="PCCH",
        description=(
            "Annual rate of change of headline CPI / HICP inflation (%). "
            "Pass countries=[...] or ['ALL'] to include ECB HICP member states."
        ),
        step_fill=False,
        members=(
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.U2.N.000000.4D0.ANR",
                "PCCH",
                "Euro Area HICP YoY",
                country="EA",
                frequency="M",
            ),
            IndicatorMember(
                "estat",
                "estat:prc_hicp_minr:M.RCH_A.TOTAL.EA",
                "PCCH",
                "Eurostat EA HICP YoY",
                country="EA",
                frequency="M",
            ),
            IndicatorMember(
                "snb",
                "snb:plkopr:D0=VVP",
                "PCCH",
                "Switzerland CPI YoY",
                country="CH",
                frequency="M",
            ),
            # Extended EU HICP YoY member states (1-dim union batchable in 1 ECB call)
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.DE.N.000000.4D0.ANR",
                "PCCH",
                "Germany HICP YoY",
                country="DE",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.FR.N.000000.4D0.ANR",
                "PCCH",
                "France HICP YoY",
                country="FR",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.IT.N.000000.4D0.ANR",
                "PCCH",
                "Italy HICP YoY",
                country="IT",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.IE.N.000000.4D0.ANR",
                "PCCH",
                "Ireland HICP YoY",
                country="IE",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.GR.N.000000.4D0.ANR",
                "PCCH",
                "Greece HICP YoY",
                country="GR",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.NL.N.000000.4D0.ANR",
                "PCCH",
                "Netherlands HICP YoY",
                country="NL",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.AT.N.000000.4D0.ANR",
                "PCCH",
                "Austria HICP YoY",
                country="AT",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.PL.N.000000.4D0.ANR",
                "PCCH",
                "Poland HICP YoY",
                country="PL",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.CZ.N.000000.4D0.ANR",
                "PCCH",
                "Czech Republic HICP YoY",
                country="CZ",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.HU.N.000000.4D0.ANR",
                "PCCH",
                "Hungary HICP YoY",
                country="HU",
                frequency="M",
                default_member=False,
            ),
            IndicatorMember(
                "ecb",
                "ecb:HICP:M.CY.N.000000.4D0.ANR",
                "PCCH",
                "Cyprus HICP YoY",
                country="CY",
                frequency="M",
                default_member=False,
            ),
        ),
    ),
}


def align_as_of(
    observations: tuple[Observation, ...],
    as_of: datetime.date,
    *,
    step_fill: bool = True,
) -> Observation | None:
    """Return the latest non-null observation on or before `as_of` (step/forward-fill)."""
    valid = [o for o in observations if o.value is not None and o.date <= as_of]
    if not valid:
        return None
    if step_fill:
        return valid[-1]
    return valid[-1]
