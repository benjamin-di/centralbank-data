"""Every subject for many countries: the right series, or an honest note about what is missing.

Adding a series family can quietly change the answer to questions about its neighbours. This grid
asks the common ones for every country at once, so such a change cannot pass unnoticed.
"""

from __future__ import annotations

import re

import pytest

from centralbank_data.countries import country_name
from centralbank_data.search import countries_in, tokenize
from centralbank_data.service import CentralBankService
from tests.conftest import FakeTransport

AREAS = [
    "EA",
    "DE",
    "FR",
    "IT",
    "ES",
    "NL",
    "CH",
    "SE",
    "NO",
    "DK",
    "PL",
    "GR",
    "IE",
    "GB",
    "US",
    "JP",
    "CA",
    "AU",
    "KR",
    "CN",
    "IN",
    "BR",
    "TR",
    "MX",
    "ZA",
    "SG",
    "NZ",
    "AR",
    "NG",
    "VN",
    "EG",
    "PK",
]
# What people type -> the only series that may answer it without a note.
SUBJECTS = {
    "inflation": r"HICP:M\.\w+\.N\.000000|LONG_CPI|prc_hicp|plkopr|MM23:D7G7|M\.CP\.GR\._Z\._Z\.GY|imf:CPI:\w+\.CPI\._T\.YOY",
    "cost of living index": r"$^|MM23:D7BT|M\.CP\.IX",
    "CPI index": r"$^|MM23:D7BT|M\.CP\.IX",
    "core inflation": r"XEF000|TXCP01|DKO8|BPCCRO",
    "core CPI": r"XEF000|TXCP01|DKO8",
    "core PCE inflation": r"BPCCRO",
    "M2 money supply": r"H6:M2",
    "food inflation": r"FOOD00|CPI\.PA\.CP01\.|D7G8|imf:CPI:\w+\.CPI\.CP01\.YOY",
    "producer price inflation": r"sts_inppd_m",
    "unemployment": r"TOTAL\.PC_ACT|UNEMP|MGSX|LS:\w+\.U\.PT|WEO:\w+\.LUR",
    "youth unemployment": r"Y_LT25",
    "GDP growth": r"B1GQ|IHY[RQ]|ECYX|N3Y8|A191RL|NGDP_RPCH",
    "annual growth": r"SM\.SCA\.B1GQ|B1GQ_Q\.GR\._T\.Y\.GY|IHYR|NGDP_RPCH",
    "wage growth": r"D11|KAI9|KAC3|H_EARN",
    "average weekly wages": r"$^|KAB9|KAI7",
    "industrial production": r"sts_inpr_m|PRVM\.GR\.BTE",
    "retail sales": r"sts_trtu_m|TOVM|DRSI",
    "exports": r"\.EX\.USD|IKBH|ITG:\w+\.XG",
    "imports": r"\.IM\.USD|IKBI|ITG:\w+\.MG",
    "seasonally adjusted exports": r"\.EX\.USD|IKBH",
    "goods exports": r"\.EX\.USD|ITG:\w+\.XG",
    "exports of goods and services": r"IKBH",
    "services exports": r"$^",
    "trade balance": r"IKBJ|BOKI|IKBD|NETCD_T\.GS?\.USD",
    "current account balance": r"CA_GDP|AA6H|NETCD_T\.CAB|BCA_NGDPD",
    "government debt": r"ggdebt|WS_TC:Q\.\w+\.G\.|HF6X|GGXWDG_NGDP",
    "national debt": r"ggdebt|WS_TC:Q\.\w+\.G\.|HF6X|GGXWDG_NGDP",
    "public debt to GDP": r"ggdebt|WS_TC:Q\.\w+\.G\.|HF6X|GGXWDG_NGDP",
    "household debt": r"WS_TC:Q\.\w+\.H\.",
    "private sector debt": r"WS_TC:Q\.\w+\.P\.",
    "company debt": r"$^",
    "corporate debt to GDP": r"$^",
    "bank debt": r"$^",
    "bank sector borrowing": r"$^",
    "consumer credit": r"$^",
    "budget deficit": r"ggnfa|J5II|GGXCNL_NGDP",
    "house prices": r"WS_SPP",
    "10 year bond yield": r"RIFLGFCY10|IRS:M|IRLT|ti_1_3|bdp:26|BBSIS|IUDMNPY|SEGVB10YC|10Y|rendeiduebd|YC:",
    "policy rate": r"CBPOL|FM:D|IUDBEDR|SECBREPOEFF|KPRA|snbgwdzid|OIBNAA|MFS166",
    "mortgage rate": r"MIR:M|IUMBV34|IUMTLMV",
    "share prices": r"SHARE",
    "share price index": r"$^",
    "youth employment": r"$^",
    "employment rate": r"LF24",
    "employment": r"EMP\.PS|LF24",
    "nonfarm payrolls": r"$^",
    "housing starts": r"WSDW",
    "building permits": r"$^",
    "manufacturing output": r"PRVM\.GR\.C\.",
    "CPI month on month": r"D7OE|M\.CP\.GR\._Z\._Z\.G1",
    "GDP per capita": r"NGDPDPC",
    "nominal GDP": r"\.NGDPD\.",
    "goods trade balance": r"NETCD_T\.G\.USD|BOKI",
    "goods and services trade balance": r"NETCD_T\.GS\.USD|IKBJ",
    "current account % of GDP": r"CA_GDP|AA6H|BCA_NGDPD",
    "foreign exchange reserves": r"RXF11|TRGMV",
    "GDP": r"B1GQ|IHY[RQ]|ECYX|N3Y8|A191RL|NGDP_RPCH",
    "total labour cost": r"$^",
}

# How many of the areas above must get an answer without a note, asked both ways round.
ANSWERED = {
    "inflation": 32,
    "cost of living index": 1,
    "CPI index": 2,
    "core inflation": 19,
    "core CPI": 19,
    "core PCE inflation": 1,
    "M2 money supply": 1,
    "food inflation": 25,
    "producer price inflation": 14,
    "unemployment": 31,
    "youth unemployment": 14,
    "GDP growth": 32,
    "annual growth": 32,
    "wage growth": 19,
    "average weekly wages": 1,
    "industrial production": 20,
    "manufacturing output": 9,
    "employment": 5,
    "housing starts": 5,
    "CPI month on month": 7,
    "retail sales": 22,
    "exports": 29,
    "imports": 29,
    "seasonally adjusted exports": 25,
    "goods exports": 29,
    "exports of goods and services": 1,
    "trade balance": 30,
    "current account balance": 31,
    "government debt": 32,
    "national debt": 32,
    "public debt to GDP": 32,
    "household debt": 27,
    "private sector debt": 27,
    "budget deficit": 32,
    "house prices": 26,
    "10 year bond yield": 24,
    "policy rate": 25,
    "mortgage rate": 9,
    "share prices": 25,
    "GDP per capita": 31,
    "nominal GDP": 31,
    "goods trade balance": 30,
    "goods and services trade balance": 30,
    "current account % of GDP": 31,
    "foreign exchange reserves": 31,
    "GDP": 32,
}


@pytest.fixture(scope="module")
def svc(tmp_path_factory: pytest.TempPathFactory) -> CentralBankService:
    return CentralBankService(cache_dir=tmp_path_factory.mktemp("grid"), transport=FakeTransport())


# The central bank of the whole area sets it, so the euro-area series answers for a member.
MONETARY_UNION = {"policy rate"}


@pytest.mark.parametrize("subject", SUBJECTS)
def test_the_right_series_or_a_note(svc: CentralBankService, subject: str) -> None:
    """A note excuses only what it names: another country, or another subject."""
    allowed = re.compile(SUBJECTS[subject])
    wrong = []
    answered = 0
    for area in AREAS:
        name = country_name(area)
        good = 0
        for query in (f"{name} {subject}", f"{subject} in {name}"):
            hits = [h for h in svc.search(query, limit=3) if h.kind == "series"]
            if not hits:
                continue
            top = hits[0]
            named = countries_in(tokenize(top.title))
            here = not named or area in named or (subject in MONETARY_UNION and "EA" in named)
            on_subject = allowed.search(top.id) is not None
            said_country = name in top.not_covered
            said_subject = any(note != name for note in top.not_covered)
            if (not here and not said_country) or (not on_subject and not said_subject):
                wrong.append(f"{query!r} -> {top.id} {top.title!r} {top.not_covered}")
            good += here and on_subject and not top.not_covered
        answered += good == 2
    assert not wrong, "\n".join(wrong)
    assert answered >= ANSWERED.get(subject, 0), f"only {answered} countries answered"
