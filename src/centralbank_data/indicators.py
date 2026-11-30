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
                "ecb", "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV", "PCPA", "Deposit Facility Rate"
            ),
            IndicatorMember("boe", "boe:IADB:IUDBEDR", "PCPA", "Official Bank Rate"),
            IndicatorMember("snb", "snb:snbgwdzid:D0=LZ", "PCPA", "SNB Policy Rate"),
            IndicatorMember(
                "riksbank", "riksbank:SWEA:SECBREPOEFF", "PCPA", "Riksbank Policy Rate"
            ),
            IndicatorMember("nb", "nb:IR:B.KPRA.SD.R", "PCPA", "Norges Bank Key Policy Rate"),
            IndicatorMember(
                "nationalbanken",
                "nationalbanken:DNRENTD:INSTRUMENT=ODKNAA,LAND=DK,OPGOER=E",
                "PCPA",
                "Danmarks Nationalbank Official Discount Rate",
            ),
            IndicatorMember("bis", "bis:WS_CBPOL:D.XM", "PCPA", "BIS Euro Area policy rate"),
        ),
    ),
    "overnight_rate": IndicatorDef(
        key="overnight_rate",
        name="Overnight Risk-Free Benchmark Rate",
        unit="PCPA",
        description="Official overnight money-market benchmark rate (% per annum).",
        step_fill=True,
        members=(
            IndicatorMember("ecb", "ecb:EST:B.EU000A2X2A25.WT", "PCPA", "€STR"),
            IndicatorMember("boe", "boe:IADB:IUDSOIA", "PCPA", "SONIA"),
            IndicatorMember("snb", "snb:snbgwdzid:D0=SARON", "PCPA", "SARON"),
            IndicatorMember("riksbank", "riksbank:SWESTR:SWESTR", "PCPA", "SWESTR"),
            IndicatorMember("nb", "nb:SHORT_RATES:B.NOWA.ON.R", "PCPA", "NOWA"),
        ),
    ),
    "gov_yield_10y": IndicatorDef(
        key="gov_yield_10y",
        name="10-Year Sovereign Government Bond Yield",
        unit="PCPA",
        description="10-year benchmark sovereign yield (% per annum).",
        step_fill=True,
        members=(
            IndicatorMember(
                "ecb", "ecb:YC:B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y", "PCPA", "Euro Area AAA 10Y"
            ),
            IndicatorMember("boe", "boe:IADB:IUDMNPY", "PCPA", "UK 10Y par gilt yield"),
            IndicatorMember(
                "bbk",
                "bbk:BBSIS:D.I.ZAR.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A",
                "PCPA",
                "Germany 10Y Bund Svensson yield",
            ),
            IndicatorMember("riksbank", "riksbank:SWEA:SEGVB10YC", "PCPA", "Sweden 10Y Gov Bond"),
            IndicatorMember(
                "nb", "nb:GOVT_GENERIC_RATES:B.10Y.GBON", "PCPA", "Norway 10Y government bond"
            ),
            IndicatorMember(
                "bdp", "bdp:26:12099459", "PCPA", "Portugal 10Y Treasury bond yield (daily)"
            ),
            IndicatorMember(
                "bde", "bde:ti_1_3:D_G0B1F0ZP", "PCPA", "Spain 10Y government bond yield (daily)"
            ),
        ),
    ),
    "cpi_yoy": IndicatorDef(
        key="cpi_yoy",
        name="Headline Consumer Price Inflation (YoY)",
        unit="PCCH",
        description="Annual rate of change of headline CPI / HICP inflation (%).",
        step_fill=False,
        members=(
            IndicatorMember("ecb", "ecb:HICP:M.U2.N.000000.4D0.ANR", "PCCH", "Euro Area HICP YoY"),
            IndicatorMember(
                "estat", "estat:prc_hicp_minr:M.RCH_A.TOTAL.EA", "PCCH", "Eurostat EA HICP YoY"
            ),
            IndicatorMember("snb", "snb:plkopr:D0=VVP", "PCCH", "Switzerland CPI YoY"),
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
