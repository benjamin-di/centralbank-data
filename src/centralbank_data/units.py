"""Plain-English names for the unit codes publishers use."""

from __future__ import annotations

import re

_PERCENT_YOY = "percent change on a year earlier"
_LABELS = {
    "PCPA": "percent per year",
    "Per cent per year": "percent per year",
    "IRT_M3": "percent per year",
    "PROZENT": "percent per year",
    "R": "percent per year",
    "PCCH": "percent change",
    "RCH_A": _PERCENT_YOY,
    "PCH_SM": _PERCENT_YOY,
    "CLV_PCH_SM": _PERCENT_YOY,
    "Year-on-year changes, in per cent": _PERCENT_YOY,
    "PCH_PRE": "percent change on the previous period",
    "CLV_PCH_PRE": "percent change on the previous period",
    "PCCH_SAAR": "percent change on the previous quarter, at an annual rate",
    "PCT": "percent",
    "PC": "percent",
    "PC_ACT": "percent of the labour force",
    "PC_POP": "percent of the population of that age",
    "PC_GDP": "percent of GDP",
    "Percentage of GDP": "percent of GDP",
    "INDEX": "index",
    "BALANCE": "balance of positive and negative answers",
    "COUNT": "number",
    "THOUSANDS": "thousands",
    "PERSONS": "persons",
    "EUR": "euros",
    "USD": "US dollars",
    "USD_SAAR": "US dollars at an annual rate",
    "USD_CHAINED": "inflation-adjusted (chained) US dollars",
    "USD_CHAINED_SAAR": "inflation-adjusted (chained) US dollars at an annual rate",
    "GBP": "pounds sterling",
    "CHF": "Swiss francs",
}
_SCALES = {3: "thousand", 6: "million", 9: "billion", 12: "trillion"}
PAIR_RE = re.compile(r"\b([A-Z]{3})/([A-Z]{3})\b")


def unit_label(unit: str | None, multiplier: int | None = 0, title: str = "") -> str | None:
    """Say in words what a value is measured in, or None when the publisher does not say.

    A title such as "EUR/CHF ..." states the pair as base and quote: Swiss francs per euro.
    """
    pair = PAIR_RE.search(title)
    if pair is not None:
        return f"{pair.group(2)} per {pair.group(1)}"
    if unit is None:
        return None
    label = _LABELS.get(unit, unit)
    if label == "percent change":  # one code for every horizon; the title knows which
        if re.search(r"\bYoY\b|annual rate of change", title):
            label = _PERCENT_YOY
        elif re.search(r"\b[MQ]oM?Q?\b", title):
            label = "percent change on the previous period"
    if not multiplier:
        return label
    scale = _SCALES.get(multiplier, f"10^{multiplier}")
    return f"{scale} {label}"
