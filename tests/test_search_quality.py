"""Search exam: everyday questions must surface the right series, not zero hits."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from centralbank_data.countries import COUNTRIES, EURO_AREA_MEMBERS, UNCURATED_COUNTRIES
from centralbank_data.models import DatasetInfo
from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.search import countries_in, parse_query, reversed_pair, tokenize
from centralbank_data.service import CentralBankService
from tests.conftest import FakeTransport

# Real dataset names, including the near-misses that used to win ("house" ~ "household").
CATALOG = {
    "estat": [
        ("TPS00203", "Unemployment rate"),
        ("UNE_RT_M", "Unemployment by sex and age – monthly data"),
        ("NRG_PC_202", "Gas prices for household consumers - bi-annual data"),
        ("NRG_PC_204", "Electricity prices for household consumers - bi-annual data"),
        ("PRC_HPI_Q", "House price index (2015 = 100) - quarterly data"),
        ("GOV_10DD_EDPT1", "Government deficit/surplus, debt and associated data"),
        ("STS_INPR_M", "Production in industry - monthly data"),
        ("EI_BSCO_M", "Consumers - monthly data"),
    ],
    "ecb": [
        ("BLS", "Bank Lending Survey Statistics"),
        ("CISS", "Composite Indicator of Systemic Stress"),
        ("ILM", "Internal Liquidity Management"),
        ("JDF_ICP_COICOP_INW", "HICP - Expenditure weights, breakdown by purpose of consumption"),
        ("RPP", "Residential Property Price Index Statistics"),
    ],
    "bis": [
        ("WS_SPP", "Selected residential property prices"),
        ("WS_TC", "Credit to the non-financial sector"),
        ("WS_DSR", "Debt service ratios"),
        ("WS_EER", "Effective exchange rates"),
    ],
}

ECB_YIELD = "ecb:IRS:M.{}.L.L40.CI.0000.EUR.N.Z"
HICP = "ecb:HICP:M.{}.N.000000.4D0.ANR"
JOBLESS = "estat:une_rt_m:M.SA.TOTAL.PC_ACT.T.{}"
GDP = "estat:namq_10_gdp:Q.CLV_PCH_SM.SCA.B1GQ.{}"
HOMES = "bis:WS_SPP:Q.{}.N.771"
DEBT = "estat:gov_10q_ggdebt:Q.GD.S13.PC_GDP.{}"
MORTGAGE = "ecb:MIR:M.{}.B.A2C.AM.R.A.2250.EUR.N"

EXAM = [
    ("UK bank rate", "boe:IADB:IUDBEDR"),
    ("Bank of England base rate", "boe:IADB:IUDBEDR"),
    ("What is the current UK interest rate?", "boe:IADB:IUDBEDR"),
    ("ECB deposit rate", "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"),
    ("ECB refi rate", "ecb:FM:D.U2.EUR.4F.KR.MRR_FR.LEV"),
    ("Swiss policy rate", "snb:snbgwdzid:D0=LZ"),
    ("Sweden policy rate", "riksbank:SWEA:SECBREPOEFF"),
    ("Norges Bank key rate", "nb:IR:B.KPRA.SD.R"),
    ("Danish central bank rate", "nationalbanken:DNRENTD:INSTRUMENT=OIBNAA,LAND=DK,OPGOER=E"),
    ("Fed funds rate", "bis:WS_CBPOL:D.US"),
    ("Bank of Japan policy rate", "bis:WS_CBPOL:D.JP"),
    ("Poland interest rate", "bis:WS_CBPOL:D.PL"),
    ("UK inflation CPI", "ons:MM23:D7G7.M"),
    ("UK core CPI", "ons:MM23:DKO8.M"),
    ("UK food inflation", "ons:MM23:D7G8.M"),
    ("UK unemployment rate", "ons:LMS:MGSX.M"),
    ("Bhutan unemployment rate", "imf:LS:BTN.U.PT.A"),
    ("UK employment rate", "ons:LMS:LF24.M"),
    ("UK GDP growth", "ons:QNA:IHYR.Q"),
    ("UK monthly GDP", "ons:MGDP:ECYX.M"),
    ("British wages", "ons:LMS:KAI9.M"),
    ("UK government debt to GDP", "ons:PUSF:HF6X.M"),
    ("UK budget deficit", "ons:PUSF:J5II.M"),
    ("UK trade balance", "ons:MRET:IKBJ.M"),
    ("UK services trade balance", "ons:MRET:IKBD.M"),
    ("UK exports", "ons:MRET:IKBH.M"),
    ("UK alcohol inflation", "ons:MM23:D7GM.M"),
    ("UK tobacco inflation", "ons:MM23:D7GN.M"),
    ("UK rent inflation", "ons:MM23:D7GQ.M"),
    ("UK consumer spending", "ons:QNA:ABJR.Q"),
    ("UK average weekly earnings", "ons:LMS:KAB9.M"),
    ("UK GDP per capita growth", "ons:QNA:N3Y8.Q"),
    ("UK GDP per capita", "imf:WEO:GBR.NGDPDPC.A"),
    ("US inflation", "bis:WS_LONG_CPI:M.US.771"),
    ("Swiss inflation", "snb:plkopr:D0=VVP"),
    ("eurozone inflation", HICP.format("U2")),
    ("euro area core inflation", "ecb:HICP:M.U2.N.XEF000.4D0.ANR"),
    ("German inflation rate", HICP.format("DE")),
    ("Spanish CPI", HICP.format("ES")),
    ("Norway inflation", "estat:prc_hicp_minr:M.RCH_A.TOTAL.NO"),
    ("Germany unemployment rate", JOBLESS.format("DE")),
    ("jobless rate in Spain", JOBLESS.format("ES")),
    ("unemployment in Greece", JOBLESS.format("EL")),
    ("euro area unemployment", JOBLESS.format("EA21")),
    ("Italy GDP growth", GDP.format("IT")),
    ("French economic growth", GDP.format("FR")),
    ("euro area GDP", GDP.format("EA21")),
    ("UK house prices", HOMES.format("GB")),
    ("German property prices", HOMES.format("DE")),
    ("Portugal home prices", HOMES.format("PT")),
    ("UK mortgage rates", "boe:IADB:IUMBV34"),
    ("mortgage rates", MORTGAGE.format("U2")),
    ("Italian mortgage rate", MORTGAGE.format("IT")),
    ("German 10 year yield", "bbk:BBSIS:D.I.ZAR.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A"),
    ("10y bund yield", "bbk:BBSIS:D.I.ZAR.ZI.EUR.S1311.B.A604.R10XX.R.A.A._Z._Z.A"),
    ("UK 10y gilt", "boe:IADB:IUDMNPY"),
    ("10-year gilt yield", "boe:IADB:IUDMNPY"),
    ("BTP yield", ECB_YIELD.format("IT")),
    ("French government bond yield", ECB_YIELD.format("FR")),
    ("Italy 10-year bond yield", ECB_YIELD.format("IT")),
    ("Swiss 10 year government bond", "snb:rendeiduebd:D0=CHF,D1=10J"),
    ("Spain 10Y bond", "bde:ti_1_3:D_G0B1F0ZP"),
    ("EUR/USD", "ecb:EXR:D.USD.EUR.SP00.A"),
    ("euro dollar exchange rate", "ecb:EXR:D.USD.EUR.SP00.A"),
    ("EUR CHF fx rate", "ecb:EXR:D.CHF.EUR.SP00.A"),
    ("pound dollar exchange rate", "boe:IADB:XUDLUSS"),
    ("SONIA", "boe:IADB:IUDSOIA"),
    ("€STR", "ecb:EST:B.EU000A2X2A25.WT"),
    ("3-month Euribor", "ecb:FM:M.U2.EUR.RT.MM.EURIBOR3MD_.HSTA"),
    ("euro area M3 money supply", "ecb:BSI:M.U2.Y.V.M30.X.1.U2.2300.Z01.E"),
    ("German banks NPL ratio", "ecb:SUP:Q.DE.W0._Z.I7005._T.SII._Z._Z._Z.PCT.C"),
    ("euro area bank return on equity", "ecb:SUP:Q.B01.W0._Z.I2003._T.SII._Z._Z._Z.PCT.C"),
    # Found by an adversarial check: each of these missed, or answered about another country
    ("cost of living UK", "ons:MM23:D7G7.M"),
    ("price growth in France", HICP.format("FR")),
    ("harmonised inflation Netherlands", HICP.format("NL")),
    ("Ireland joblessness", JOBLESS.format("IE")),
    ("Austria recession", GDP.format("AT")),
    ("Swiss real estate", HOMES.format("CH")),
    ("EURSEK", "ecb:EXR:D.SEK.EUR.SP00.A"),
    ("USDJPY", "ecb:EXR:D.JPY.EUR.SP00.A"),
    ("dollar krone", "nb:EXR:B.USD.NOK.SP"),
    ("bank profitability Germany", "ecb:SUP:Q.DE.W0._Z.I2003._T.SII._Z._Z._Z.PCT.C"),
    ("Polish zloty euro", "ecb:EXR:D.PLN.EUR.SP00.A"),
    ("overnight sterling rate", "boe:IADB:IUDSOIA"),
    ("Turkish inflation", "bis:WS_LONG_CPI:M.TR.771"),
    ("Türkiye inflation", "bis:WS_LONG_CPI:M.TR.771"),
    ("Brazil policy rate", "bis:WS_CBPOL:D.BR"),
    ("South Korea policy rate", "bis:WS_CBPOL:D.KR"),
    ("Croatia unemployment", JOBLESS.format("HR")),
    ("Estonia house prices", HOMES.format("EE")),
    ("US unemployment rate", JOBLESS.format("US")),
    ("German mortgage rates", MORTGAGE.format("DE")),
    ("German policy rate", "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV"),
    # Misses from a blind exam written by someone who had not seen the product
    ("What is the Fed funds target rate?", "bis:WS_CBPOL:D.US"),
    ("ESTR overnight rate", "ecb:EST:B.EU000A2X2A25.WT"),
    ("Czech 3m PRIBOR", "estat:irt_st_m:M.IRT_M3.CZ"),
    ("core inflation in France", "ecb:HICP:M.FR.N.XEF000.4D0.ANR"),
    ("How fast is the German economy growing in real terms?", GDP.format("DE")),
    ("German mortgage interest rate", MORTGAGE.format("DE")),
    ("What are mortgage interest rates in the UK right now?", "boe:IADB:IUMBV34"),
    ("Swiss M3", "snb:snbmonagg:D0=VV,D1=GM3"),
    ("Italian banking sector ROE", "ecb:SUP:Q.IT.W0._Z.I2003._T.SII._Z._Z._Z.PCT.C"),
    # Second blind exam: phrasing that a synonym list alone does not survive
    ("official ECB main refinancing rate for Austria", "ecb:FM:D.U2.EUR.4F.KR.MRR_FR.LEV"),
    ("long-term sovereign borrowing cost in Greece", ECB_YIELD.format("GR")),
    ("Poland core CPI excluding volatile items", "ecb:HICP:M.PL.N.XEF000.4D0.ANR"),
    ("How many people are unemployed in Latvia, as a percentage?", JOBLESS.format("LV")),
    ("constant-price GDP growth in Denmark", GDP.format("DK")),
    ("Compare home price growth in Germany and France", HOMES.format("DE")),
    ("how many Norwegian kroner to one euro?", "ecb:EXR:D.NOK.EUR.SP00.A"),
    (
        "how fast is M1 money supply growing in the eurozone?",
        "ecb:BSI:M.U2.Y.V.M10.X.I.U2.2300.Z01.A",
    ),
    ("housing loan interest rate for households in the Netherlands", MORTGAGE.format("NL")),
    ("bank lending survey", "ecb:BLS"),
    ("government debt", DEBT.format("EA21")),
    ("Greece government debt to GDP ratio", DEBT.format("EL")),
    ("Brazil public debt", "bis:WS_TC:Q.BR.G.A.N.770.A"),
    ("Italy food inflation", "ecb:HICP:M.IT.N.FOOD00.4D0.ANR"),
    ("Spain real GDP growth QoQ", "estat:namq_10_gdp:Q.CLV_PCH_PRE.SCA.B1GQ.ES"),
    ("How fast are wages growing in Czechia?", "estat:lc_lci_r2_q:Q.CA.PCH_SM.B-S.D11.CZ"),
    ("Denmark retail sales volume YoY", "estat:sts_trtu_m:M.VOL_SLS.G47.CA.PCH_SM.DK"),
    ("Finland youth unemployment rate", "estat:une_rt_m:M.SA.Y_LT25.PC_ACT.T.FI"),
    (
        "Norway's latest producer price index annual change",
        "estat:sts_inppd_m:M.PRC_PRR_DOM.B-E36.NSA.PCH_SM.NO",
    ),
    ("Ireland industrial production", "estat:sts_inpr_m:M.PRD.B-D.CA.PCH_SM.IE"),
    ("Belgium budget deficit % of GDP", "estat:gov_10q_ggnfa:Q.PC_GDP.SCA.S13.B9.BE"),
    ("Germany current account balance", "oecd:KEI:DEU.Q.CA_GDP.PT_B1GQ._T.Y._Z"),
    ("household debt to GDP in South Africa", "bis:WS_TC:Q.ZA.H.A.M.770.A"),
    ("BRAZIL SELIC RATE", "bis:WS_CBPOL:D.BR"),
    ("how fast are wages growing in the UK", "ons:LMS:KAI9.M"),
    ("UK retail sales volume monthly change", "ons:DRSI:J5EC.M"),
    ("US CORE PCE INFLATION", "bea:NIPAM:BPCCRO"),
    ("US PCE inflation", "bea:NIPAM:BPCERO"),
    ("US core inflation", "bea:NIPAM:BPCCRO"),
    ("US M2 money supply", "fed:H6:M2.M"),
    ("US core CPI", "oecd:PRICES:USA.M.N.CPI.IX._TXCP01_NRG.N._Z"),
    ("US CPI month on month", "oecd:KEI:USA.M.CP.GR._Z._Z.G1"),
    ("US core CPI month on month", "oecd:PRICES:USA.M.N.CPI.PC._TXCP01_NRG.N.G1"),
    ("US housing starts", "oecd:ACTIVITY:USA.M.WSDW.IX.F41.Y._Z._Z.N"),
    ("US average hourly earnings", "oecd:EARNINGS:USA.EAR.IX.Y._Z.S1D.M"),
    ("US wage growth", "oecd:KEI:USA.M.H_EARN.GR.C.Y.GY"),
    ("how many people are employed in the US", "oecd:KEI:USA.M.EMP.PS._T.Y._Z"),
    ("US industrial production", "oecd:KEI:USA.M.PRVM.GR.BTE.Y.GY"),
    ("Japan manufacturing output", "oecd:KEI:JPN.M.PRVM.GR.C.Y.GY"),
    ("What is the current US 10-year Treasury yield?", "fed:H15:RIFLGFCY10_N.B"),
    ("US 2 year treasury", "fed:H15:RIFLGFCY02_N.B"),
    ("US personal saving rate", "bea:NIPAM:A072RC"),
    ("Canada real GDP growth", "oecd:KEI:CAN.Q.B1GQ_Q.GR._T.Y.GY"),
    ("Japan 10-year government bond yield", "oecd:KEI:JPN.M.IRLT.PA._Z._Z._Z"),
    ("Japan core inflation", "oecd:PRICES2018:JPN.M.N.CPI.PA._TXCP01_NRG.N.GY"),
    ("USD KRW exchange rate", "bis:WS_XRU:D.KR.KRW.A"),
    ("industrial production", "estat:sts_inpr_m:M.PRD.B-D.CA.PCH_SM.EA21"),
    ("systemic stress indicator", "ecb:CISS"),
]


@pytest.fixture(scope="module")
def svc(tmp_path_factory: pytest.TempPathFactory) -> CentralBankService:
    service = CentralBankService(
        cache_dir=tmp_path_factory.mktemp("search"), transport=FakeTransport()
    )
    for provider, names in CATALOG.items():
        service._cache.put_catalog(
            provider,
            [DatasetInfo(provider, ds_id, provider.upper(), name) for ds_id, name in names],
        )
    return service


@pytest.mark.parametrize(("question", "expected"), EXAM, ids=[q for q, _ in EXAM])
def test_everyday_question_finds_the_right_series(
    svc: CentralBankService, question: str, expected: str
) -> None:
    top = [h.id for h in svc.search(question, limit=3)]
    assert expected in top, f"{question!r} returned {top}"


def test_a_named_country_never_returns_another_country(svc: CentralBankService) -> None:
    hits = svc.search("Germany inflation", limit=50)
    series = [h for h in hits if h.kind == "series"]
    assert series[0].id == HICP.format("DE")
    assert all(countries_in(tokenize(h.title)) == {"DE"} for h in series)


MEASURES = (
    "inflation",
    "policy rate",
    "unemployment",
    "GDP growth",
    "house prices",
    "10 year bond yield",
    "mortgage rate",
)


@pytest.mark.parametrize("iso", sorted(COUNTRIES | UNCURATED_COUNTRIES))
def test_no_country_is_ever_answered_with_another(svc: CentralBankService, iso: str) -> None:
    """Regression: "Turkish inflation" listed euro-area inflation first, without a warning."""
    name = (COUNTRIES | UNCURATED_COUNTRIES)[iso][0]
    allowed = {iso, "EA"} if iso in EURO_AREA_MEMBERS else {iso}
    for measure in MEASURES:
        for hit in svc.search(f"{name} {measure}", limit=10):
            if hit.kind == "series":
                about = countries_in(tokenize(hit.title))
                assert not about or about & allowed, (name, measure, hit.title)
                assert name not in hit.not_covered, (name, measure, hit.title)
            elif iso not in countries_in(tokenize(hit.title)):
                assert name in hit.not_covered, (name, measure, hit.title)


def test_parts_of_a_question_without_an_answer_are_reported(svc: CentralBankService) -> None:
    top = svc.search("London house prices", limit=1)[0]
    assert top.not_covered == ("london",)
    assert svc.search("UK house prices", limit=1)[0].not_covered == ()
    pair = {h.id: h.not_covered for h in svc.search("Germany and France inflation", limit=5)}
    assert pair[HICP.format("DE")] == ("France",) and pair[HICP.format("FR")] == ("Germany",)


@pytest.mark.parametrize(
    ("query", "gap"),
    [
        ("German CPI MoM", "mom"),
        ("Germany month on month inflation", "month on month"),
        ("Germany real house prices", "real"),
        ("Germany house price index", "index"),
        ("UK inflation target", "target"),
        ("Germany unemployment forecast", "forecast"),
        ("Germany 5 year yield", "5 year"),
        ("energy inflation Germany", "energy"),
        ("Germany monthly inflation", "monthly"),
        ("EUR/USD monthly average", "monthly"),
        ("total number of unemployed Germany", "number of"),
    ],
)
def test_a_word_that_changes_the_measure_is_matched_or_reported(
    svc: CentralBankService, query: str, gap: str
) -> None:
    """Regression: these returned annual, nominal or observed values as a complete answer."""
    series = [h for h in svc.search(query, limit=10) if h.kind == "series"]
    assert series and gap in series[0].not_covered, series[:1]


@pytest.mark.parametrize("country", ["Germany", "France", "Canada", "Greece"])
def test_a_share_of_gdp_is_not_gdp(svc: CentralBankService, country: str) -> None:
    """Regression: 'Germany GDP growth' returned debt, whose title says '% of GDP'."""
    for hit in svc.search(f"{country} GDP growth", limit=3):
        assert "debt" not in hit.title and "balance" not in hit.title, hit


@pytest.mark.parametrize(
    ("query", "title", "note"),
    [
        ("CHF to EUR", "EUR/CHF rate", "CHF to EUR (this is CHF per EUR)"),
        ("Swiss franc to euro exchange rate", "EUR/CHF rate", "CHF to EUR (this is CHF per EUR)"),
        ("EUR/CHF", "EUR/CHF rate", None),
        ("francs per euro", "EUR/CHF rate", None),
        ("euros per franc", "EUR/CHF rate", "CHF to EUR (this is CHF per EUR)"),
        ("euro", "EUR/CHF rate", None),
        ("USD KRW exchange rate", "USD/KRW exchange rate", None),
        ("hong kong dollar to us dollar", "USD/HKD rate", "HKD to USD (this is HKD per USD)"),
    ],
)
def test_a_pair_quoted_the_other_way_says_so(query: str, title: str, note: str | None) -> None:
    """Regression: 0.93 francs per euro was given for 'Swiss franc to euro'."""
    assert reversed_pair(query, title) == note


def test_every_curated_pair_admits_when_it_is_the_other_way_round() -> None:
    """Regression: roubles, pesos and dinars were missing from the check."""
    pairs = 0
    for config in load_provider_configs().values():
        for seed in config.seed_series:
            pair = re.search(r"\b([A-Z]{3})/([A-Z]{3})\b", seed.title)
            if pair is None:
                continue
            base, quote = pair.groups()
            pairs += 1
            assert reversed_pair(f"{quote}/{base}", seed.title) is not None, seed.title
            assert reversed_pair(f"{base}/{quote}", seed.title) is None, seed.title
            assert reversed_pair(f"{quote} per {base}", seed.title) is None, seed.title
    assert pairs > 60


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("us exports", "oecd:KEI:USA.M.EX.USD._T.Y._Z"),
        ("imports of the us", "oecd:KEI:USA.M.IM.USD._T.Y._Z"),
        ("UK trade surplus", "ons:MRET:IKBJ.M"),
        ("UK goods exports", "oecd:KEI:GBR.M.EX.USD._T.Y._Z"),
        ("UK exports of goods and services", "ons:MRET:IKBH.M"),
        ("how many dollars to one pound?", "boe:IADB:XUDLUSS"),
        ("how many euros for one pound?", "boe:IADB:XUDLERS"),
        ("how many yen is a dollar", "bis:WS_XRU:D.JP.JPY.A"),
    ],
)
def test_context_in_a_title_does_not_decide_the_answer(
    svc: CentralBankService, query: str, expected: str
) -> None:
    """Regression: 'us exports' found Australia, whose title said 'US dollars'."""
    top = svc.search(query, limit=1)[0]
    assert (top.id, top.not_covered) == (expected, ())


@pytest.mark.parametrize(
    ("query", "gap"),
    [
        ("France tobacco inflation", "tobacco"),
        ("France alcohol inflation", "alcohol"),
        ("US share price index", "index"),
        ("US monthly share price change", "monthly"),
    ],
)
def test_a_part_or_another_horizon_is_reported(
    svc: CentralBankService, query: str, gap: str
) -> None:
    assert all(gap in h.not_covered for h in svc.search(query, limit=3))


@pytest.mark.parametrize(
    "query",
    [
        "German banking sector debt to GDP",
        "UK banks net borrowing",
        "France total labour costs",
        "UK services imports",
    ],
)
def test_what_nobody_publishes_here_has_no_exact_answer(
    svc: CentralBankService, query: str
) -> None:
    assert all(h.not_covered for h in svc.search(query, limit=5))


def test_us_as_a_pronoun_is_not_a_country() -> None:
    for query in ("tell us about inflation in France", "give us the ECB rate"):
        assert "US" not in {g.country for g in parse_query(query)}


def test_matching_qualifiers_are_not_reported(svc: CentralBankService) -> None:
    for query in ("Germany real GDP YoY", "Germany nominal house prices", "German CPI YoY"):
        assert svc.search(query, limit=1)[0].not_covered == (), query


def test_two_measures_both_appear(svc: CentralBankService) -> None:
    gaps = {h.id: h.not_covered for h in svc.search("US inflation and interest rate", limit=10)}
    assert gaps["bis:WS_LONG_CPI:M.US.771"] == ("interest rate",)
    assert gaps["bis:WS_CBPOL:D.US"] == ("inflation",)


def test_core_inflation_can_be_asked_for_by_what_it_excludes(svc: CentralBankService) -> None:
    for query in ("France inflation excluding energy and food", "France core inflation"):
        top = svc.search(query, limit=1)[0]
        assert "XEF000" in top.id, query


@pytest.mark.parametrize("without", ["ex food", "excluding food", "without energy"])
def test_leaving_out_only_food_or_only_energy_is_not_core_inflation(
    svc: CentralBankService, without: str
) -> None:
    """Regression: core inflation leaves out both, but was given as an exact answer."""
    top = svc.search(f"France inflation {without}", limit=1)[0]
    assert "XEF000" in top.id
    assert top.not_covered == (f"excluding only {without.split()[1]}",)
    assert svc.search("France inflation ex food and energy", limit=1)[0].not_covered == ()


@pytest.mark.parametrize(
    "query",
    ["WHAT IS GDP?", "IS GDP GROWING?", "What IS GDP?", "IS THERE INFLATION AND IS GDP GROWING"],
)
def test_a_question_in_capitals_is_not_about_iceland(svc: CentralBankService, query: str) -> None:
    hits = svc.search(query, limit=5)
    assert hits and all("IS" in h.not_covered for h in hits)
    assert not any("Iceland" in h.title for h in hits)


@pytest.mark.parametrize(
    ("query", "wanted"),
    [
        ("IT GDP VS DE GDP", {"Italy", "Germany"}),
        ("NO CPI VS US CPI", {"Norway", "United States"}),
        ("AT CPI VS BE CPI", {"Austria", "Belgium"}),
        ("DE CPI - BE CPI", {"Germany", "Belgium"}),
        ("IT, DE, FR GDP", {"Italy", "Germany", "France"}),
        ("WHAT IS THE INFLATION IN GERMANY AND IT", {"Germany", "Italy"}),
    ],
)
def test_every_country_of_a_comparison_in_capitals_is_kept(
    svc: CentralBankService, query: str, wanted: set[str]
) -> None:
    """Regression: the code that is also a word was dropped without being reported."""
    hits = [h for h in svc.search(query, limit=50) if h.kind == "series"]
    for hit in hits:
        assert wanted & set(hit.not_covered) == {c for c in wanted if c not in hit.title}, hit
    assert {c for c in wanted for h in hits if c in h.title} == wanted


def _read(query: str) -> tuple[set[str | None], set[str]]:
    """Return the countries a query was taken to name and the parts it could not decide."""
    groups = parse_query(query)
    return (
        {g.country for g in groups if g.kind == "country"},
        {g.label for g in groups if g.kind == "qualifier" and not g.alternatives},
    )


@pytest.mark.parametrize("query", [q for q, _ in EXAM])
def test_a_question_means_the_same_in_capitals(query: str) -> None:
    countries, _ = _read(query)
    shouted, undecided = _read(query.upper())
    assert shouted <= countries | undecided and countries <= shouted | undecided


@pytest.mark.parametrize(
    ("query", "word"),
    [
        ("GDP IS GOING UP?", "IS"),
        ("GDP IS GROWING", "IS"),
        ("CURRENT INFLATION RATE IN %", "IN"),
        ("INFLATION NO LONGER RISING", "NO"),
        ("INFLATION MAY BE FALLING", "BE"),
        ("MY MORTGAGE RATE", "MY"),
        ("RATES AT RECORD HIGH", "AT"),
        ("WHY IS IT RISING", "IT"),
        ("HOUSE PRICES IN DECEMBER", "IN"),
        ("INFLATION RATE, IN %", "IN"),
        ("INFLATION IN 2023 VS IN 2024", "IN"),
        ("IS IT CPI OR HICP?", "IT"),
        ("How much IS GDP?", "IS"),
    ],
)
def test_a_word_in_capitals_is_not_taken_for_a_country(query: str, word: str) -> None:
    countries, undecided = _read(query)
    assert not countries and word in undecided


@pytest.mark.parametrize("first", ["IT", "NO", "AT", "BE", "IN", "IS", "MY", "DE"])
@pytest.mark.parametrize("second", ["IT", "NO", "AT", "BE", "IN", "IS", "MY", "DE"])
@pytest.mark.parametrize(
    "template",
    [
        "{} GDP VS {} GDP",
        "{} AND {} CPI",
        "CPI {} {}",
        "GDP OF {} VS GDP OF {}",
        "{} GDP AGAINST {} GDP",
        "How does {} GDP compare against {} GDP?",
        "CPI DE {} FR {}",
        "{} GDP - {} GDP",
        "Compare CPI for BR {} CN {} ZA",
    ],
)
def test_no_code_in_a_comparison_disappears(first: str, second: str, template: str) -> None:
    countries, undecided = _read(template.format(first, second))
    assert {first, second} <= countries | undecided


def test_a_code_left_out_of_a_list_is_reported(svc: CentralBankService) -> None:
    hits = svc.search("WHAT IS THE CPI OF DE IT FR", limit=5)
    assert hits and all("IT" in h.not_covered for h in hits)


def test_two_kinds_of_rate_in_a_comparison_both_appear(svc: CentralBankService) -> None:
    gaps = {h.id: h.not_covered for h in svc.search("UK interest rate vs mortgage rate", limit=10)}
    assert gaps["boe:IADB:IUDBEDR"] == ("mortgage rate",)
    assert gaps["boe:IADB:IUMBV34"] == ("interest rate",)
    single = svc.search("housing loan interest rate Netherlands", limit=1)[0]
    assert single.not_covered == ()


def test_an_undecidable_code_is_reported(svc: CentralBankService) -> None:
    assert "IS" in svc.search("WHAT IS CORE INFLATION NOW", limit=1)[0].not_covered


@pytest.mark.parametrize(
    "query",
    [
        "How much are bonuses in the UK?",
        "UK bank savings rate",
        "UK public sector banks net borrowing",
    ],
)
def test_a_neighbouring_subject_is_never_an_exact_answer(
    svc: CentralBankService, query: str
) -> None:
    """Regression: total pay, household saving and debt without banks were given as the answer."""
    assert all(h.not_covered for h in svc.search(query, limit=5))


def test_what_a_title_leaves_out_does_not_match(svc: CentralBankService) -> None:
    for word in ("energy", "food", "alcohol", "tobacco"):
        for hit in svc.search(f"UK {word} inflation", limit=50):
            assert hit.id != "ons:MM23:DKO8.M" or word in hit.not_covered, word


def test_narrow_and_broad_money_are_different_things(svc: CentralBankService) -> None:
    assert "M3" in svc.search("euro area broad money", limit=1)[0].title
    assert "M1" in svc.search("euro area narrow money", limit=1)[0].title
    assert not [h for h in svc.search("Swiss narrow money", limit=10) if h.kind == "series"]


def test_property_prices_are_never_answered_with_consumer_prices(svc: CentralBankService) -> None:
    """Regression: a tuned synonym turned Japanese property prices into consumer inflation."""
    for hit in svc.search("property price growth in Japan", limit=10):
        assert "inflation" not in hit.title.lower(), hit.title


def test_comparisons_list_both_series_before_any_dataset(svc: CentralBankService) -> None:
    svc._cache.put_catalog(
        "nbb", [DatasetInfo("nbb", "BOTH", "NBB", "Inflation: Estonia, Latvia and Lithuania")]
    )
    hits = svc.search("headline inflation in Estonia vs Latvia", limit=3)
    assert {h.id for h in hits[:2]} == {HICP.format("EE"), HICP.format("LV")}


def test_filler_words_are_not_reported_as_gaps(svc: CentralBankService) -> None:
    for query in ("How high is unemployment in Spain?", "German CPI inflation YoY", "UK bank rate"):
        assert svc.search(query, limit=1)[0].not_covered == (), query


def test_benchmark_names_do_not_match_inside_each_other(svc: CentralBankService) -> None:
    """ESTR is part of the spelling of SWESTR, which is the Swedish benchmark."""
    assert not [h for h in svc.search("ESTR overnight rate", limit=10) if h.provider == "riksbank"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("INFLATION IN GERMANY", {"DE"}),
        ("Inflation IN Germany", {"DE"}),
        ("US CPI", {"US"}),
        ("UK GDP", {"GB"}),
        ("IT inflation", {"IT"}),
        ("IT and FR inflation", {"IT", "FR"}),
        ("Germany\u2019s inflation", {"DE"}),
        ("Germany's inflation", {"DE"}),
        ("IS INFLATION RISING IN THE US", {"US"}),
        ("IT GDP", {"IT"}),
        ("Germany and IT inflation", {"DE", "IT"}),
        ("NO inflation", {"NO"}),
        ("IT GDP GROWTH YOY", {"IT"}),
        ("NO HOUSE PRICES YOY", {"NO"}),
        ("3m ROBOR", {"RO"}),
        ("3-month STIBOR", set()),
    ],
)
def test_country_codes_capitals_and_possessives(
    svc: CentralBankService, query: str, expected: set[str]
) -> None:
    series = [h for h in svc.search(query, limit=50) if h.kind == "series"]
    assert {c for h in series for c in countries_in(tokenize(h.title))} == expected
    assert all("s" not in h.not_covered for h in series)


def test_the_ecb_answers_for_members_only_on_monetary_policy(svc: CentralBankService) -> None:
    """Regression: 'Germany GDP and policy rate' returned euro-area GDP as Germany's."""
    ids = {h.id for h in svc.search("Germany GDP and policy rate", limit=50)}
    assert GDP.format("DE") in ids and "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV" in ids
    assert GDP.format("EA21") not in ids
    rate = svc.search("Germany GDP and policy rate", limit=50)
    assert next(h for h in rate if h.id == GDP.format("DE")).not_covered == ("policy rate",)


def test_household_energy_is_not_a_house_price(svc: CentralBankService) -> None:
    ids = [h.id for h in svc.search("house prices", limit=50)]
    assert "estat:PRC_HPI_Q" in ids
    assert not {"estat:NRG_PC_202", "estat:NRG_PC_204"} & set(ids)


def test_nonsense_and_symbols_return_nothing(svc: CentralBankService) -> None:
    for query in ("zebra crossing", "€", "?!", "e", "the"):
        assert svc.search(query) == [], query


def test_lower_case_words_are_not_country_codes() -> None:
    assert not [g for g in parse_query("is it no longer at par") if g.kind == "country"]
    assert [g.country for g in parse_query("IT inflation") if g.kind == "country"] == ["IT"]


def test_ids_provider_names_and_uncurated_ids_resolve(svc: CentralBankService) -> None:
    assert svc.search("boe:IADB:IUDSOIA")[0].id == "boe:IADB:IUDSOIA"
    assert {h.provider for h in svc.search("snb", limit=50)} == {"snb"}
    assert [h.id for h in svc.search("bis:WS_TC:Q.DE.N.A.M.770.A")] == ["bis:WS_TC"]


def test_provider_filter_always_applies(svc: CentralBankService) -> None:
    assert svc.search("CPI: Germany", provider="ecb", limit=1)[0].id == HICP.format("DE")
    for query in ("ecb:BLS", "ecb:EXR:D.USD.EUR.SP00.A", "ecb", "bank lending survey"):
        assert all(h.provider == "bis" for h in svc.search(query, provider="bis")), query


def test_instrument_names_imply_their_country(svc: CentralBankService) -> None:
    """Reviewer case: a gilt query ranked euro-area and Norwegian yields first."""
    for query, provider in (("10-year gilt yield", "boe"), ("10 year bund yield", "bbk")):
        assert svc.search(query, limit=1)[0].provider == provider, query


def test_curated_hits_carry_unit_and_frequency(svc: CentralBankService) -> None:
    hit = svc.search("UK bank rate", limit=1)[0]
    assert (hit.unit, hit.frequency) == ("PCPA", "D")


def test_core_cpi_is_not_answered_with_core_pce(svc: CentralBankService) -> None:
    for query in ("US core CPI", "US CORE CPI YOY", "core CPI in the United States"):
        for hit in svc.search(query, limit=5):
            assert "_TXCP01_NRG" in hit.id or hit.not_covered, hit


@pytest.mark.parametrize(
    ("query", "series_id", "gap"),
    [
        # Core PCE is not core CPI, however the question is put
        ("US CPI excluding food and energy", "oecd:PRICES:USA.M.N.CPI.IX._TXCP01_NRG.N._Z", None),
        ("US CPI core inflation", "oecd:PRICES:USA.M.N.CPI.IX._TXCP01_NRG.N._Z", None),
        ("US CPI core", "oecd:PRICES:USA.M.N.CPI.IX._TXCP01_NRG.N._Z", None),
        ("US core CPI yoy", "oecd:PRICES:USA.M.N.CPI.IX._TXCP01_NRG.N._Z", "yoy"),
        ("US monthly inflation", "oecd:KEI:USA.M.CP.GR._Z._Z.G1", None),
        ("US CPI index", "oecd:KEI:USA.M.CP.IX._Z._Z._Z", None),
        # Nobody here counts payrolls, and people in work are not a share of the population
        ("US nonfarm payrolls", None, None),
        ("US employment rate", None, None),
        ("US job growth", "oecd:KEI:USA.M.EMP.PS._T.Y._Z", "growth"),
        ("US PCE inflation excluding food and energy", "bea:NIPAM:BPCCRO", None),
        ("Germany HICP excluding energy and food", "ecb:HICP:M.DE.N.XEF000.4D0.ANR", None),
        # The rate of change is offered, but it is not the index
        ("US core PCE price index", "bea:NIPAM:BPCCRO", "index"),
        ("US personal consumption expenditures price index", "bea:NIPAM:BPCERO", "index"),
        ("US personal consumption expenditures growth", "bea:NIPAM:DPCERO", None),
        ("Fed inflation target", "oecd:KEI:USA.M.CP.GR._Z._Z.GY", "target"),
        # 3 years are not 3 months, and 1 month is not 1 year
        ("US 3 year Treasury yield", "fed:H15:RIFLGFCY03_N.B", None),
        ("US 3 month Treasury yield", "fed:H15:RIFLGFCM03_N.B", None),
        ("US 1m treasury yield", "fed:H15:RIFLGFCM01_N.B", None),
        ("US 4 year Treasury yield", "fed:H15:RIFLGFCY10_N.B", "4 year"),
        ("12 month euribor", "ecb:FM:M.U2.EUR.RT.MM.EURIBOR1YD_.HSTA", None),
        ("US M2 not seasonally adjusted", "fed:H6:M2.M", "unadjusted"),
        ("US unadjusted exports", "oecd:KEI:USA.M.EX.USD._T.Y._Z", "unadjusted"),
        ("current Fed rate", "bis:WS_CBPOL:D.US", None),
        ("federal reserve interest rate", "bis:WS_CBPOL:D.US", None),
        ("Fed's current rate", "bis:WS_CBPOL:D.US", None),
        ("Fed unemployment rate", "estat:une_rt_m:M.SA.TOTAL.PC_ACT.T.US", None),
        ("Riksbank rate", "riksbank:SWEA:SECBREPOEFF", None),
        ("Bank of England current rate", "boe:IADB:IUDBEDR", None),
        ("US one month Treasury yield", "fed:H15:RIFLGFCM01_N.B", None),
        ("UK one year mortgage rate", "boe:IADB:IUMTLMV", "1 year"),
        ("UK two year mortgage rate", "boe:IADB:IUMBV34", None),
        ("US PCE growth", "bea:NIPAM:DPCERO", None),
    ],
)
def test_near_misses_are_told_apart(
    svc: CentralBankService, query: str, series_id: str | None, gap: str | None
) -> None:
    """Regression: each of these returned a neighbouring measure as a complete answer."""
    top = next((h for h in svc.search(query, limit=5) if h.kind == "series"), None)
    assert (top.id if top else None) == series_id
    assert top is None or top.not_covered == ((gap,) if gap else ())


@pytest.mark.parametrize(
    ("query", "series_id", "gap"),
    [
        ("Germany GDP", "estat:namq_10_gdp:Q.CLV_PCH_SM.SCA.B1GQ.DE", None),
        ("how big is the German economy", "imf:WEO:DEU.NGDPD.A", None),
        ("size of the US economy", "imf:WEO:USA.NGDPD.A", None),
        ("Singapore current account balance as % of GDP", "imf:WEO:SGP.BCA_NGDPD.A", None),
        ("New Zealand unemployment rate", "imf:LS:NZL.U.PT.Q", None),
        ("US trade deficit", "imf:BOP:USA.NETCD_T.G.USD.Q", None),
        ("US federal deficit", "imf:WEO:USA.GGXCNL_NGDP.A", "federal"),
        ("China monthly trade balance", "imf:BOP:CHN.NETCD_T.G.USD.Q", "monthly"),
        ("China foreign exchange reserves", "imf:IL:CHN.RXF11_REVS.USD.M", None),
        ("bank reserves Germany", None, None),
        ("Niger inflation", "imf:CPI:NER.CPI._T.YOY_PCH_PA_PT.M", None),
        ("Sudan GDP", None, None),
        ("Guinea exchange rate", None, None),
        ("North Korea inflation", None, None),
        ("US reserves including gold", "imf:IL:USA.TRGMV_REVS.USD.M", None),
        ("Germany reserves excluding gold", "imf:IL:DEU.RXF11_REVS.USD.M", None),
        ("reserves at the Fed", None, None),
        ("RBNZ rate", "bis:WS_CBPOL:D.NZ", None),
        ("Thailand rates", "bis:WS_CBPOL:D.TH", None),
        ("Reserve Bank of Australia rate", "bis:WS_CBPOL:D.AU", None),
        ("ECB marginal lending rate", "ecb:FM:D.U2.EUR.4F.KR.MLFR.LEV", None),
        ("ECB lending rate", "ecb:FM:D.U2.EUR.4F.KR.MLFR.LEV", None),
        ("Fed lending rate", "bis:WS_CBPOL:D.US", "lending"),
        ("Fed annual rate", "bis:WS_CBPOL:D.US", "annual"),
        ("Norges Bank rate", "nb:IR:B.KPRA.SD.R", None),
        ("BOK rate", "bis:WS_CBPOL:D.KR", None),
        ("Bank of Japan 3 month rate", "oecd:KEI:JPN.M.IR3TIB.PA._Z._Z._Z", None),
        ("Germany rates", "ecb:FM:D.U2.EUR.4F.KR.DFR.LEV", None),
        ("bank rate in Bangladesh", "imf:MFS_IR:BGD.MFS172_RT_PT_A_PT.M", "bank rate"),
        ("US reserves not including gold", "imf:IL:USA.RXF11_REVS.USD.M", None),
        ("UK growth rate of real GDP level", "ons:QNA:IHYR.Q", "level"),
        ("UK quarterly GDP growth", "ons:QNA:IHYQ.Q", None),
        ("Nepal policy rate", None, None),
        ("Bangladesh policy rate", "imf:MFS_IR:BGD.MFS172_RT_PT_A_PT.M", None),
        ("UK GDP per capita change", "ons:QNA:N3Y8.Q", None),
        ("UK growth in GDP per head", "ons:QNA:N3Y8.Q", None),
        ("UK real GDP level", "ons:QNA:ABMI.Q", None),
        ("UK goods and services deficit", "ons:MRET:IKBJ.M", None),
        ("US goods and services deficit", "imf:BOP:USA.NETCD_T.GS.USD.Q", None),
        ("US income per capita", None, None),
        ("PCE growth rate", "bea:NIPAM:DPCERO", None),
        ("Dominica inflation", "imf:CPI:DMA.CPI._T.YOY_PCH_PA_PT.M", None),
        ("Italy general government gross debt", "estat:gov_10q_ggdebt:Q.GD.S13.PC_GDP.IT", None),
        (
            "How fast did the US economy grow last quarter?",
            "oecd:KEI:USA.Q.B1GQ_Q.GR._T.Y.G1",
            None,
        ),
    ],
)
def test_the_rest_of_the_world_and_its_neighbours(
    svc: CentralBankService, query: str, series_id: str | None, gap: str | None
) -> None:
    """Regression: adding 1,600 series for 190 countries moved several of these answers."""
    top = next((h for h in svc.search(query, limit=5) if h.kind == "series"), None)
    assert (top.id if top else None) == series_id
    assert top is None or top.not_covered == ((gap,) if gap else ())


def test_provider_capability_flags_from_toml(tmp_path: Path) -> None:
    """Provider capability flags in TOML drive revalidator sets and multi-country dataset search."""
    from centralbank_data.revalidator import BATCHED_PROVIDERS, CONDITIONAL_304_PROVIDERS

    configs = load_provider_configs()
    assert {"bis", "ecb", "estat", "imf", "oecd"} <= {
        name for name, cfg in configs.items() if cfg.multi_country
    }
    assert {name for name, cfg in configs.items() if cfg.live_paginated_schema} == {"bdp", "ons"}
    assert {"bdp", "bea", "bis", "bde", "ecb", "snb"} <= set(CONDITIONAL_304_PROVIDERS)
    assert {"bis", "ecb", "estat", "imf", "oecd"} <= set(BATCHED_PROVIDERS)

    # Country-qualified dataset search surfaces multi-country IMF/OECD datasets with honest gaps
    local_svc = CentralBankService(cache_dir=tmp_path)
    local_svc._cache.put_catalog(
        "imf",
        [
            DatasetInfo(
                provider="imf",
                dataset_id="WEO",
                agency_id="IMF",
                name="World Economic Outlook",
                description="Macroeconomic projections",
            )
        ],
    )
    local_svc._cache.put_catalog(
        "oecd",
        [
            DatasetInfo(
                provider="oecd",
                dataset_id="ACTIVITY",
                agency_id="OECD",
                name="Short-term economic activity",
                description="Car registrations and retail trade",
            )
        ],
    )
    imf_hits = local_svc.search("World Economic Outlook Nigeria", provider="imf", limit=10)
    assert any(h.kind == "dataset" and h.id == "imf:WEO" and h.not_covered for h in imf_hits)
    oecd_hits = local_svc.search("car registrations Japan", provider="oecd", limit=10)
    assert any(h.kind == "dataset" and h.id == "oecd:ACTIVITY" and h.not_covered for h in oecd_hits)
