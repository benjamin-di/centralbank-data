"""Every subject for many countries: the right series, or an honest note about what is missing.

Adding a series family can quietly change the answer to questions about its neighbours. This grid
asks the common ones for every country at once, so such a change cannot pass unnoticed.
"""

from __future__ import annotations

import re

import pytest

from centralbank_data.countries import COUNTRIES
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
]
# What people type -> the only series that may answer it without a note.
SUBJECTS = {
    "inflation": r"HICP:M\.\w+\.N\.000000|LONG_CPI|prc_hicp|plkopr|MM23:D7G7|M\.CP\.GR",
    "cost of living index": r"$^|MM23:D7BT",
    "CPI index": r"$^|MM23:D7BT",
    "core inflation": r"XEF000|TXCP01|DKO8|BPCCRO",
    "core CPI": r"XEF000|TXCP01|DKO8",
    "core PCE inflation": r"BPCCRO",
    "M2 money supply": r"H6:M2",
    "food inflation": r"FOOD00|CP01|D7G8",
    "producer price inflation": r"sts_inppd_m",
    "unemployment": r"TOTAL\.PC_ACT|UNEMP|MGSX",
    "youth unemployment": r"Y_LT25",
    "GDP growth": r"B1GQ|IHY[RQ]|ECYX|N3Y8|A191RL",
    "annual growth": r"SM\.SCA\.B1GQ|B1GQ_Q\.GR\._T\.Y\.GY|IHYR",
    "wage growth": r"D11|KAI9|KAC3",
    "average weekly wages": r"$^|KAB9|KAI7",
    "industrial production": r"sts_inpr_m",
    "retail sales": r"sts_trtu_m|TOVM|DRSI",
    "exports": r"\.EX\.USD|IKBH",
    "imports": r"\.IM\.USD|IKBI",
    "seasonally adjusted exports": r"\.EX\.USD|IKBH",
    "goods exports": r"\.EX\.USD",
    "exports of goods and services": r"IKBH",
    "services exports": r"$^",
    "trade balance": r"IKBJ|BOKI|IKBD",
    "current account balance": r"CA_GDP|AA6H",
    "government debt": r"ggdebt|WS_TC:Q\.\w+\.G\.|HF6X",
    "national debt": r"ggdebt|WS_TC:Q\.\w+\.G\.|HF6X",
    "public debt to GDP": r"ggdebt|WS_TC:Q\.\w+\.G\.|HF6X",
    "household debt": r"WS_TC:Q\.\w+\.H\.",
    "private sector debt": r"WS_TC:Q\.\w+\.P\.",
    "company debt": r"$^",
    "corporate debt to GDP": r"$^",
    "bank debt": r"$^",
    "bank sector borrowing": r"$^",
    "consumer credit": r"$^",
    "budget deficit": r"ggnfa|J5II",
    "house prices": r"WS_SPP",
    "10 year bond yield": r"RIFLGFCY10|IRS:M|IRLT|ti_1_3|bdp:26|BBSIS|IUDMNPY|SEGVB10YC|10Y|rendeiduebd|YC:",
    "policy rate": r"CBPOL|FM:D|IUDBEDR|SECBREPOEFF|KPRA|snbgwdzid|OIBNAA",
    "mortgage rate": r"MIR:M|IUMBV34|IUMTLMV",
    "share prices": r"SHARE",
    "share price index": r"$^",
    "youth employment": r"$^",
    "total labour cost": r"$^",
}


@pytest.fixture(scope="module")
def svc(tmp_path_factory: pytest.TempPathFactory) -> CentralBankService:
    return CentralBankService(cache_dir=tmp_path_factory.mktemp("grid"), transport=FakeTransport())


@pytest.mark.parametrize("subject", SUBJECTS)
def test_the_right_series_or_a_note(svc: CentralBankService, subject: str) -> None:
    allowed = re.compile(SUBJECTS[subject])
    wrong = []
    for area in AREAS:
        name = COUNTRIES[area][0]
        for query in (f"{name} {subject}", f"{subject} in {name}"):
            hits = [h for h in svc.search(query, limit=3) if h.kind == "series"]
            if not hits or hits[0].not_covered:
                continue
            top = hits[0]
            named = countries_in(tokenize(top.title))
            if not allowed.search(top.id) or (named and area not in named and "EA" not in named):
                wrong.append(f"{query!r} -> {top.id} {top.title!r}")
    assert not wrong, "\n".join(wrong)
