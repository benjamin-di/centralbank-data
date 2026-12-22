"""Plain-English query understanding for curated series and dataset names.

A query becomes groups of interchangeable phrases ("uk" ~ "united kingdom", "cpi" ~ "inflation").
Hits are ranked by how much of the query they cover, so one unmatched word no longer hides every
result. Two rules keep that honest: a series about one country never answers a question about
another, and every hit lists the parts of the query it does not cover.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Literal

from centralbank_data.countries import COUNTRIES, EURO_AREA_MEMBERS, UNCURATED_COUNTRIES
from centralbank_data.units import PAIR_RE

_TOKEN_RE = re.compile(r"[a-z0-9]+")
# One token per tenor, so that the 3 of "3 year" cannot match a 3-month series.
_TENOR_RE = re.compile(r"\b(\d{1,2})\s*-?\s*(years?|yrs?|y|months?|mo|m)\b")
_NUMBER_WORDS = {
    word: str(number)
    for number, word in enumerate(
        ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven")
        + ("twelve",),
        start=1,
    )
} | {"fifteen": "15", "twenty": "20", "thirty": "30"}
_WORDED_TENOR_RE = re.compile(
    rf"\b({'|'.join(_NUMBER_WORDS)})(?=[ -]+(?:year|month)s?\b(?! (?:ago|earlier)))"
)
_TENOR_TOKEN_RE = re.compile(r"(\d+)(?:year|month)")
_UNADJUSTED_RE = re.compile(
    r"\b(?:(?:not|non|without)[ -]+season(?:al|ally)[ -]+adjust(?:ed|ment)"
    r"|seasonally unadjusted|unadjusted|nsa)\b"
)
_MAX_GROUPS = 12
_MAX_QUERY_CHARS = 300

# Function words and words for movement or measurement: they never name a statistic.
_STOPWORDS = frozenset(
    [
        "a",
        "about",
        "against",
        "all",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "between",
        "by",
        "can",
        "compare",
        "compared",
        "comparison",
        "did",
        "do",
        "does",
        "each",
        "every",
        "fast",
        "for",
        "from",
        "get",
        "give",
        "had",
        "has",
        "have",
        "high",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "low",
        "make",
        "many",
        "me",
        "most",
        "much",
        "my",
        "no",
        "not",
        "of",
        "off",
        "on",
        "one",
        "or",
        "our",
        "out",
        "over",
        "per",
        "please",
        "right",
        "set",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "under",
        "up",
        "vs",
        "versus",
        "was",
        "we",
        "were",
        "what",
        "whats",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
        "change",
        "changed",
        "changes",
        "changing",
        "climbing",
        "data",
        "decline",
        "declining",
        "dropping",
        "expanding",
        "fall",
        "falling",
        "figure",
        "figures",
        "going",
        "grow",
        "growing",
        "increase",
        "increasing",
        "",
        "",
        "move",
        "moving",
        "",
        "",
        "percent",
        "percentage",
        "pct",
        "",
        "rise",
        "rising",
        "series",
        "shrinking",
        "show",
        "statistic",
        "statistics",
        "stats",
        "terms",
        "trend",
        "",
        "current",
        "currently",
        "last",
        "latest",
        "newest",
        "now",
        "recent",
        "recently",
        "today",
        "benchmark",
        "headline",
        "",
        "",
    ]
)
# Words that appear in most titles and therefore say little about relevance.
_WEAK_TOKENS = frozenset(
    ["rate", "year", "month", "total", "bank", "banks", "banking", "sector", "official", "national"]
)

# Each entry: phrases people type -> phrases that satisfy them in a title or keyword list.
_CONCEPTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    # Before inflation, so "home price growth" is about homes
    (
        (
            "real estate price",
            "real estate",
            "residential property",
            "housing market",
            "property market",
            "house price",
            "housing price",
            "home price",
            "property price",
            "dwelling price",
        ),
        ("house price", "property price", "dwelling price"),
    ),
    (
        (
            "core inflation rate",
            "core inflation",
            "underlying inflation",
        ),
        ("core inflation", "core pce inflation", "excluding energy"),
    ),
    # Core PCE and core CPI are different measures: asking for one must not find the other
    (
        ("core cpi inflation", "core cpi", "core hicp", "core consumer prices"),
        ("cpi core inflation", "hicp core inflation"),
    ),
    (
        (
            "core personal consumption expenditures inflation",
            "core personal consumption expenditures price",
            "core pce inflation",
            "core pce price",
            "core pce",
        ),
        ("core pce inflation",),
    ),
    (
        (
            "personal consumption expenditures inflation",
            "personal consumption expenditures price",
            "pce inflation",
            "pce price",
            "pce",
        ),
        ("pce inflation", "core pce inflation"),
    ),
    (
        (
            "consumer spending",
            "consumer expenditure",
            "household spending",
            "pce growth",
            "real pce",
        ),
        ("consumer spending",),
    ),
    (
        (
            "harmonised inflation",
            "harmonized inflation",
            "consumer price index",
            "consumer prices",
            "cost of living",
            "price growth",
            "price level",
            "headline inflation",
            "inflation rate",
            "inflation",
            "cpi",
            "hicp",
        ),
        ("inflation", "hicp", "cpi", "consumer price"),
    ),
    (
        (
            "central bank rate",
            "interest rate decision",
            "key interest rate",
            "key policy rate",
            "official bank rate",
            "official cash rate",
            "fed funds target rate",
            "target rate",
            "bank rate",
            "base rate",
            "cash rate",
            "fed funds rate",
            "federal reserve interest rate",
            "federal reserve rate",
            "fed interest rate",
            "fed policy rate",
            "fed rate",
            "federal funds rate",
            "fed funds",
            "key rate",
            "official rate",
            "policy rate",
            "repo rate",
            "selic rate",
            "selic",
            "interest rate",
        ),
        ("policy rate", "bank rate", "deposit facility rate"),
    ),
    # What a bank pays savers, which is not the share of income households save
    (
        ("bank savings rate", "savings account rate", "savings account", "bank savings"),
        ("savings account", "household deposit rate"),
    ),
    (("deposit rate", "dfr"), ("deposit facility", "deposit rate")),
    (("refi rate", "refinancing rate", "mro"), ("main refinancing",)),
    (
        ("mortgage interest rate", "mortgage lending rate", "home loan rate", "mortgage rate"),
        ("mortgage rate", "mortgage lending rate", "mortgage standard variable rate"),
    ),
    (
        (
            "home loan",
            "house loan",
            "housing loan",
            "mortgage",
        ),
        ("mortgage", "house purchase"),
    ),
    (("employment rate",), ("employment rate",)),  # a share, unlike the number in work
    (
        (
            "jobless rate",
            "unemployment rate",
            "out of work",
            "joblessness",
            "jobless",
            "unemployed",
            "unemployment",
            "labour market",
            "labor market",
        ),
        ("unemployment",),
    ),
    (
        ("trade deficit", "trade surplus", "balance of trade", "trade balance"),
        ("trade balance",),
    ),
    (
        (
            "current account deficit",
            "current account surplus",
            "current account balance",
            "current account",
        ),
        ("current account",),
    ),
    # A deficit without another word is the government's
    (
        (
            "government budget deficit",
            "government budget balance",
            "budget deficit",
            "budget surplus",
            "budget balance",
            "fiscal deficit",
            "fiscal surplus",
            "fiscal balance",
            "government deficit",
            "government surplus",
            "public deficit",
            "deficit",
        ),
        ("budget balance", "budget deficit", "public sector net borrowing"),
    ),
    # Nobody curates these; they are not the central bank's foreign currency
    (("gold reserve",), ("gold holdings",)),
    (("balance sheet",), ("central bank assets",)),
    (("income per capita", "income per head", "income per person"), ("income per head",)),
    (
        (
            "bank reserve",
            "reserve balance",
            "reserve requirement",
            "reserves at the fed",
            "reserves at the federal reserve",
            "reserves at the ecb",
            "reserves at the central bank",
        ),
        ("reserve balances",),
    ),
    (
        ("gdp per capita growth", "gdp per head growth", "growth in gdp per capita"),
        ("gdp per head growth",),
    ),
    # How large an economy is, or how rich its people: neither is its growth, so the series carry
    # a joined word that the many questions about "GDP" cannot match
    (
        (
            "gross domestic product per capita",
            "gross domestic product per person",
            "gdp per capita",
            "gdp per person",
            "gdp per head",
        ),
        ("gdppercapita",),
    ),
    (
        (
            "nominal gross domestic product",
            "nominal gdp",
            "size of the economy",
            "gdp in dollar",
            "gdp in us dollar",
            "gdp in usd",
            "gdp size",
        ),
        ("nominalgdp",),
    ),
    (
        (
            "foreign exchange reserve",
            "foreign currency reserve",
            "international reserve",
            "official reserve",
            "currency reserve",
            "foreign reserve",
            "forex reserve",
            "fx reserve",
        ),
        ("foreign exchange reserve",),
    ),
    (
        (
            "gross domestic product",
            "economic growth",
            "economic output",
            "economy growth",
            "economy growing",
            "economy grow",
            "economy shrinking",
            "growth rate",
            "gdp growth",
            "recession",
            "economy",
            "gdp",
        ),
        ("gdp", "gross domestic product"),
    ),
    (
        (
            "sovereign borrowing cost",
            "government borrowing cost",
            "borrowing cost",
            "sovereign bond yield",
            "government bond yield",
            "sovereign yield",
            "government yield",
            "government bond",
            "bond yield",
            "yield",
            "gilt",
            "bund",
            "btp",
            "oat",
        ),
        ("yield", "government bond"),
    ),
    (("ten year",), ("10 year",)),
    (
        ("risk free rate", "overnight rate", "overnight benchmark", "rfr", "overnight"),
        ("overnight", "short term rate"),
    ),
    (("estr", "ester"), ("str", "short term rate")),
    (("foreign exchange", "exchange rate", "fx rate", "forex", "fx"), ("exchange rate",)),
    (("money supply",), ("money supply", "broad money", "narrow money")),
    (("broad money",), ("broad money",)),
    (("narrow money",), ("narrow money",)),
    (
        ("interbank interest rate", "interbank lending rate", "interbank rate", "interbank"),
        ("interbank rate",),
    ),
    (
        ("non performing loan ratio", "non performing loan", "npl ratio", "npl"),
        ("npl", "non performing"),
    ),
    (("return on equity", "bank profitability", "profitability", "roe"), ("return on equity",)),
    (
        ("common equity tier 1 ratio", "bank capital ratio", "cet 1 ratio", "cet1 ratio", "cet1"),
        ("cet1",),
    ),
    (("net interest margin", "nim"), ("net interest margin",)),
    (("liquidity coverage ratio", "lcr"), ("liquidity coverage",)),
    (
        (
            "producer price inflation",
            "producer price index",
            "producer price",
            "ppi",
            "factory gate",
        ),
        ("producer price",),
    ),
    (
        ("government debt", "national debt", "public debt", "sovereign debt", "state debt"),
        ("government debt", "public debt", "national debt"),
    ),
    # Nobody curates these; without them "bank debt" would match government debt
    (
        (
            "banking sector debt",
            "bank sector debt",
            "banking debt",
            "bank debt",
            "bank net borrowing",
            "bank borrowing",
            "banking sector borrowing",
            "bank sector borrowing",
            "bank credit",
            "bank sector credit",
            "banking sector credit",
        ),
        ("bank liabilities",),
    ),
    (("us dollar", "dollar", "buck", "usd"), ("usd",)),
    (("pound sterling", "british pound", "sterling", "pound", "cable", "gbp"), ("gbp", "sterling")),
    (("euro", "eur"), ("eur",)),
    (("japanese yen", "yen", "jpy"), ("jpy",)),
    (("swiss franc", "franc", "chf"), ("chf",)),
    (("chinese yuan", "renminbi", "yuan", "rmb", "cny"), ("cny",)),
    (("swedish krona", "swedish kronor", "kronor", "krona", "sek"), ("sek",)),
    (("norwegian krone", "norwegian kroner", "norwegian crown", "nok"), ("nok",)),
    (("danish krone", "danish kroner", "danish crown", "dkk"), ("dkk",)),
    (("polish zloty", "zloty", "pln"), ("pln",)),
    (("hungarian forint", "forint", "huf"), ("huf",)),
    (("czech koruna", "koruna", "czk"), ("czk",)),
    (("romanian leu", "leu", "ron"), ("ron",)),
    (("turkish lira", "lira", "try"), ("try",)),
    (("hong kong dollar", "hkd"), ("hkd",)),
    (("australian dollar", "aussie dollar", "aud"), ("aud",)),
    (("canadian dollar", "loonie", "cad"), ("cad",)),
    (("new zealand dollar", "nzd"), ("nzd",)),
    (("singapore dollar", "sgd"), ("sgd",)),
    (("korean won", "won", "krw"), ("krw",)),
    (("indian rupee", "rupee", "inr"), ("inr",)),
    (("brazilian real", "brl"), ("brl",)),
    (("mexican peso", "mxn"), ("mxn",)),
    (("south african rand", "rand", "zar"), ("zar",)),
    (("icelandic krona", "isk"), ("isk",)),
    (("israeli shekel", "shekel", "ils"), ("ils",)),
    (("indonesian rupiah", "rupiah", "idr"), ("idr",)),
    (("thai baht", "baht", "thb"), ("thb",)),
    (("malaysian ringgit", "ringgit", "myr"), ("myr",)),
    (("philippine peso", "php"), ("php",)),
    (("chilean peso", "clp"), ("clp",)),
    (("colombian peso", "cop"), ("cop",)),
    (("algerian dinar", "dzd"), ("dzd",)),
    (("kuwaiti dinar", "kwd"), ("kwd",)),
    (("macedonian denar", "mkd"), ("mkd",)),
    (("peruvian sol", "pen"), ("pen",)),
    (("serbian dinar", "rsd"), ("rsd",)),
    (("russian ruble", "russian rouble", "ruble", "rouble", "rub"), ("rub",)),
    (("saudi riyal", "sar"), ("sar",)),
    (("krone", "kroner", "crown"), ("nok", "dkk")),
)


def _stem(token: str) -> str:
    """Fold simple plurals so 'rates'/'rate' and 'securities'/'security' compare equal."""
    if len(token) > 3 and token.endswith("ies"):
        return token[:-3] + "i"
    if len(token) > 3 and token.endswith("y"):
        return token[:-1] + "i"
    if len(token) > 3 and token.endswith("s") and not token.endswith(("ss", "us", "is")):
        return token[:-1]
    return token


def _expand_tenors(match: re.Match[str]) -> str:
    number = int(match.group(1))
    if match.group(2).startswith("m"):
        return "1year" if number == 12 else f"{number}month"
    return f"{number}year"


# Words that change what is measured. They never decide whether a series matches, but one that the
# series does not carry is always reported: a nominal price is no answer to a "real" one.
_QUALIFIERS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("year on year", "year over year", "annual change", "yoy"),
        ("yoy", "annual rate", "annual growth"),
    ),
    (("month on month", "month over month", "monthly change", "mom"), ("mom", "month on month")),
    (
        ("quarter on quarter", "quarter over quarter", "quarterly change", "qoq"),
        ("qoq", "quarter on quarter"),
    ),
    (("in real terms", "real terms", "inflation adjusted", "real"), ("real",)),
    (("nominal",), ("nominal",)),
    (("unadjusted",), ("unadjusted",)),
    (("excluding gold",), ("excluding gold",)),
    (("annual", "yearly"), ("annual", "yoy")),
    (("quarterly",), ("quarterly",)),
    (("monthly",), ("monthly",)),
    (("weekly",), ("weekly",)),
    (("daily",), ("daily",)),
    (("average",), ("average",)),
    (("number of", "numbers of", "number"), ("number",)),
    (("index",), ("index",)),
    (("level",), ("level",)),
    (("public sector banks",), ("including public sector banks",)),
    # "How fast are wages growing" is not answered by how high they are
    (
        ("how fast", "growing", "growth", "rising", "increasing"),
        ("growth", "inflation", "yoy", "qoq", "mom", "change", "annual rate"),
    ),
)

_CURRENCY_CODES = frozenset(
    phrase for typed, meant in _CONCEPTS for phrase in typed if (phrase,) == meant
) | {"usd", "eur", "gbp"}
_CURRENCY_PAIR_RE = re.compile(r"\b([a-z]{3})([a-z]{3})\b")


_NO_GOLD_RE = re.compile(
    r"\b(?:(?:excluding|excl|ex|without|less|minus|non|no)|not (?:including|counting))[ .-]+gold\b"
)


def _split_currency_pair(match: re.Match[str]) -> str:
    base, quote = match.groups()
    if base in _CURRENCY_CODES and quote in _CURRENCY_CODES:
        return f"{base} {quote}"
    return match.group(0)


_POSSESSIVE_RE = re.compile(r"['\u2018\u2019\u02bc]s\b")


def _plain(text: str) -> str:
    """Drop accents and possessives; any other symbol separates words."""
    decomposed = unicodedata.normalize("NFKD", _POSSESSIVE_RE.sub("", text))
    return "".join(
        c if c.isascii() else "" if unicodedata.combining(c) else " " for c in decomposed
    )


# "Debt (% of GDP)" and "debt to GDP ratio" are about debt; GDP is only the yardstick.
_GDP_SHARE_RE = re.compile(
    r"(?:%|\bper ?cent|\bpercentage|\bshare|\bproportion) of gdp\b"
    r"|(?<=debt)(?: ?/ ?| to | as a share of | )gdp\b"
    r"|(?<=deficit)(?: ?/ ?| to | )gdp\b"
    r"|(?<=balance)(?: ?/ ?| to | )gdp\b"
)
_AFTER_GDP_SHARE_RE = re.compile(r"\bgdpshare\b[ )]*ratio\b")


_BOTH_RE = re.compile(r"\bgoods (?:and|&) services\b", re.IGNORECASE)


def tokenize(text: str) -> tuple[str, ...]:
    """Lower-case, split 'EURSEK', join tenors ('10y' -> '10year') and fold plurals."""
    shares = _GDP_SHARE_RE.sub(" gdpshare ", text.lower())
    text = _AFTER_GDP_SHARE_RE.sub("gdpshare", shares) if shares != text.lower() else text
    # The total of both is neither of them: exports of goods are not "goods and services".
    text = _BOTH_RE.sub("bothkinds", text)
    lowered = _CURRENCY_PAIR_RE.sub(_split_currency_pair, _plain(text).lower())
    lowered = _UNADJUSTED_RE.sub("unadjusted", lowered)
    lowered = _NO_GOLD_RE.sub("withoutgold", lowered)
    lowered = _WORDED_TENOR_RE.sub(lambda m: _NUMBER_WORDS[m.group(1)], lowered)
    lowered = _TENOR_RE.sub(_expand_tenors, lowered)
    return tuple(_stem(t) for t in _TOKEN_RE.findall(lowered))


@dataclass(frozen=True, slots=True)
class QueryGroup:
    """One idea in the query and every phrase that satisfies it."""

    alternatives: tuple[tuple[str, ...], ...]
    weight: float
    kind: Literal["concept", "country", "qualifier", "word"]
    label: str
    country: str | None = None
    # Euro-area names, which answer for a member country on monetary policy only.
    monetary_union: tuple[tuple[str, ...], ...] = ()


def _phrases(raw: Iterable[str]) -> tuple[tuple[str, ...], ...]:
    return tuple(dict.fromkeys(tokenize(p) for p in raw))


_CONCEPT_TABLE = tuple((_phrases(typed), _phrases(meant)) for typed, meant in _CONCEPTS)
_COUNTRY_TABLE = {iso: _phrases(names) for iso, names in (COUNTRIES | UNCURATED_COUNTRIES).items()}
_POLICY_MEANINGS = frozenset(
    meant
    for typed, meant in _CONCEPT_TABLE
    if set(_phrases(("policy rate", "overnight", "deposit rate", "refi rate"))) & set(typed)
)
_STEMMED_WEAK = frozenset(_stem(t) for t in _WEAK_TOKENS)
_STEMMED_STOP = frozenset(_stem(t) for t in _STOPWORDS)

# Longest first, so "south korea" and "guinea bissau" win over their parts.


def _phrase_table(
    entries: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...],
) -> tuple[tuple[tuple[str, ...], tuple[tuple[str, ...], ...], str], ...]:
    """Flatten a synonym table to `(typed tokens, meanings, label)`, longest phrase first."""
    return tuple(
        sorted(
            ((tokenize(p), _phrases(meant), p) for typed, meant in entries for p in typed),
            key=lambda item: -len(item[0]),
        )
    )


_CONCEPT_PHRASES = _phrase_table(_CONCEPTS)
_CORE_INFLATION, _CORE_CPI, _CORE_PCE, _POLICY_RATE = (
    next(meant for _, meant, label in _CONCEPT_PHRASES if label == wanted)
    for wanted in ("core inflation", "core cpi", "core pce", "policy rate")
)
_GDP, _NOMINAL_GDP, _GDP_PER_HEAD, _GDP_PER_HEAD_GROWTH = (
    next(meant for _, meant, label in _CONCEPT_PHRASES if label == wanted)
    for wanted in ("gdp", "nominal gdp", "gdp per capita", "gdp per head growth")
)
_CHANGE_WORDS = frozenset(
    _stem(w) for w in ("growth", "growing", "change", "increase", "yoy", "qoq", "rising")
)
_SIZE_WORDS = tuple(_stem(w) for w in ("size", "big", "biggest", "large", "largest"))
# Naming the index makes "core" one measure: core CPI is never answered with core PCE.
_CORE_FAMILIES = tuple(
    (tokenize(name), meant, label)
    for name, meant, label in (
        ("personal consumption expenditures", _CORE_PCE, "core pce"),
        ("pce", _CORE_PCE, "core pce"),
        ("consumer price", _CORE_CPI, "core cpi"),
        ("cpi", _CORE_CPI, "core cpi"),
        ("hicp", _CORE_CPI, "core cpi"),
    )
)
_QUALIFIER_PHRASES = _phrase_table(_QUALIFIERS)
_OTHER_RATES = frozenset(
    meant
    for phrase, meant, label in _CONCEPT_PHRASES
    if label in {"mortgage", "mortgage rate", "yield", "overnight", "deposit rate", "interbank"}
)
_WORDLIKE_CODES = frozenset({"AT", "BE", "IN", "IS", "IT", "MY", "NO"})
_COUNTRY_PHRASES = tuple(
    sorted(
        ((name, iso) for iso, names in _COUNTRY_TABLE.items() for name in names),
        key=lambda item: -len(item[0]),
    )
)

_CENTRAL_BANKS = _phrases(
    ("fed", "federal reserve", "ecb", "european central bank", "boe", "bank of england", "snb")
    + ("swiss national bank", "riksbank", "norges bank", "boj", "bank of japan", "rba")
    + ("bank of canada", "central bank", "reserve bank", "rbnz", "rbi", "bok", "pboc", "sarb")
)
_CENTRAL_BANK_RATES = (*_POLICY_RATE, *_phrases(("lending facility rate",)))
_POLICY_MEANINGS |= {_CENTRAL_BANK_RATES}
_MARKET_RATES = _phrases(("interbank rate", "yield"))
_BANK_WORDS = frozenset(t for name in _CENTRAL_BANKS for t in name) | {"rate"}
_IMPLIED_COUNTRY: tuple[tuple[tuple[str, ...], str], ...] = (
    (("fed",), "US"),
    (("pce",), "US"),
    (("federal", "reserve"), "US"),
    (("federal", "fund"), "US"),
    (("gilt",), "GB"),
    (("bund",), "DE"),
    (("btp",), "IT"),
    (("oat",), "FR"),
    (("estr",), "EA"),
    (("ester",), "EA"),
    (("euribor",), "EA"),
    (("sonia",), "GB"),
    (("saron",), "CH"),
    (("swestr",), "SE"),
    (("nowa",), "NO"),
    (("pribor",), "CZ"),
    (("wibor",), "PL"),
    (("bubor",), "HU"),
    (("robor",), "RO"),
    (("stibor",), "SE"),
    (("nibor",), "NO"),
    (("cibor",), "DK"),
    (("polstr",), "PL"),
    (("tibor",), "JP"),
    (("tona",), "JP"),
    (("sofr",), "US"),
    (("corra",), "CA"),
    (("selic",), "BR"),
)


def _find(tokens: Sequence[str | None], phrase: tuple[str, ...]) -> int:
    n = len(phrase)
    for i in range(len(tokens) - n + 1):
        if tuple(tokens[i : i + n]) == phrase:
            return i
    return -1


def _country_group(iso: str) -> QueryGroup:
    names = COUNTRIES.get(iso) or UNCURATED_COUNTRIES[iso]
    return QueryGroup(_COUNTRY_TABLE[iso], 1.5, "country", names[0], iso)


_GROWTH = next(
    QueryGroup(meant, 0.3, "qualifier", label)
    for _, meant, label in _QUALIFIER_PHRASES
    if label == "growth"
)
_CONNECTORS = frozenset({"and", "or", "vs", "versus", "with", "to"})
_PREPOSITIONS = frozenset({"of", "for", "from", "in"})
_LOWER_US_RE = re.compile(
    r"(?<!\b(?i:give) )(?<!\b(?i:tell) )(?<!\b(?i:show) )(?<!\b(?i:let) )(?<!\b(?i:help) )"
    r"(?<!\bfor )(?<!\bto )(?<!\bwith )(?<!\bbetween )\bus\b"
)
_GROWTH_ALONE = frozenset(
    _stem(w)
    for w in ("growth", "growing", "annual", "yearly", "quarterly", "real", "latest", "fast")
)
_CLAUSE_BREAKS = _CONNECTORS | {"against", "than"}
_QUESTION_WORDS = frozenset({"what", "how", "why", "when", "where", "which", "who", "there"})
_MEASURE_WORDS = (
    frozenset(
        token
        for phrase, _, _ in (*_CONCEPT_PHRASES, *_QUALIFIER_PHRASES)
        for token in phrase
        if token not in _STEMMED_STOP
    )
    | frozenset(token for names in _COUNTRY_TABLE.values() for name in names for token in name)
    | _STEMMED_WEAK
    | _PREPOSITIONS
)

_LEFT_OUT_PHRASES = tuple(
    sorted(
        (
            ((*tokenize(without), *tokenize(what)), label)
            for without in ("excluding", "exclude", "excl", "ex", "without", "less", "minus")
            for what, label in (
                ("food and energy", None),
                ("energy and food", None),
                ("food energy", None),
                ("energy food", None),
                ("food", "excluding only food"),
                ("energy", "excluding only energy"),
            )
        ),
        key=lambda item: -len(item[0]),
    )
)


def _is_code(word: str) -> bool:
    return len(word) == 2 and word.isupper() and word in COUNTRIES


def _means_country(words: Sequence[str], at: int, *, capitals: bool) -> bool:
    """Whether the code at this position of a clause is clearly a country, not an English word."""
    word = words[at]
    if word not in _WORDLIKE_CODES or len(words) == 1:
        return True
    lowered = [w.lower() for w in words]
    if not capitals:  # typing just this word in capitals is deliberate, except for emphasis
        if word in {"IN", "AT"}:
            return at in {0, len(words) - 1}
        return word != "IS" or not _QUESTION_WORDS & set(lowered)
    others = [w for i, w in enumerate(words) if i != at]
    if any(w in _WORDLIKE_CODES for w in others if w != "IN"):
        return False
    rest = tokenize(" ".join(w for w in others if not _is_code(w)))
    if not all(token in _MEASURE_WORDS or token[0].isdigit() for token in rest):
        return False
    if at == 0:  # "IT GDP"; but "IS GDP ...", "MY MORTGAGE ..." and "IN 2024" are phrases
        return word in {"AT", "BE", "IT", "NO"}
    return at == len(words) - 1 and lowered[at - 1] in _PREPOSITIONS  # "GDP OF IT"


def _country_codes(raw_query: str) -> tuple[list[str], list[str]]:
    """Return `(codes meant as countries, codes that may be words)`.

    AT, BE, IN, IS, IT, MY and NO are also English words. Each side of a comparison or list is
    judged alone. Such a code either restricts the search, in the few forms where it is clearly a
    country, or is reported as undecided: it is never dropped without a trace.
    """
    capitals = raw_query.isupper()
    clauses: list[list[str]] = [[]]
    for word in re.findall(r"[A-Za-z0-9]+|[,;/&+%]|(?<=\s)-(?=\s)", _plain(raw_query)):
        if word in ",;/&+-" or word.lower() in _CLAUSE_BREAKS:
            clauses.append([])
        else:
            clauses[-1].append(word)
    codes: list[str] = []
    undecided: list[str] = []
    for words in clauses:
        for at, word in enumerate(words):
            if _is_code(word):
                sure = _means_country(words, at, capitals=capitals)
                (codes if sure else undecided).append(word)
    return codes, [w for w in dict.fromkeys(undecided) if w not in codes]


def parse_query(raw_query: str) -> tuple[QueryGroup, ...]:
    """Split a query into concept, country, and plain-word groups."""
    raw_query = raw_query[:_MAX_QUERY_CHARS]
    tokens: list[str | None] = list(tokenize(raw_query))
    of_central_bank = any(_find(tokens, name) >= 0 for name in _CENTRAL_BANKS)
    concepts: list[QueryGroup] = []
    countries: dict[str, QueryGroup] = {}

    def take(phrase: tuple[str, ...]) -> bool:
        at = _find(tokens, phrase)
        if at < 0:
            return False
        tokens[at : at + len(phrase)] = [None] * len(phrase)
        return True

    # Institutions name a country but contain weak words; consume them whole.
    if take(("bank", "of", "england")):
        countries["GB"] = _country_group("GB")
    if any(take(p) for p in _phrases(("euro area", "euro zone"))):  # not the currency
        countries["EA"] = _country_group("EA")
    # Some instruments name both a country and a measure; leave the words for the measure.
    for phrase, iso in _IMPLIED_COUNTRY:
        if _find(tokens, phrase) >= 0:
            countries[iso] = _country_group(iso)

    # A deficit "in goods and services" is one of trade, not of the budget.
    if any(t in tokens for t in ("bothkind", "good", "servic", "service", "merchandise")):
        for word in ("deficit", "surpl", "surplus"):
            if word in tokens and "trade" not in tokens:
                at = tokens.index(word)
                tokens[at : at + 1] = ["trade", "balance"]
    # Published core inflation leaves out energy and food together; one alone is a different measure.
    left_out: list[str] = []
    core = False
    for phrase, only in _LEFT_OUT_PHRASES:
        if take(phrase):
            core = True
            left_out += [only] if only else []
    if core or "core" in tokens:
        families = [
            (name, m, label) for name, m, label in _CORE_FAMILIES if _find(tokens, name) >= 0
        ]
        for name, meant, label in families:
            take(name)
            if all(g.alternatives != meant for g in concepts):
                concepts.append(QueryGroup(meant, 1.5, "concept", label))
        if families:
            take(("core",))
            take(("price",))
            if not _CONNECTORS & set(_TOKEN_RE.findall(raw_query.lower())):
                take(("inflation",))
        elif core:
            concepts.append(QueryGroup(_CORE_INFLATION, 1.5, "concept", "core inflation"))

    for phrase, meant, label in _CONCEPT_PHRASES:
        while take(phrase):
            if all(g.alternatives != meant for g in concepts):
                concepts.append(QueryGroup(meant, 1.5, "concept", label))

    for phrase in _phrases(("federal reserve", "fed")):  # the country is already known
        take(phrase)
    if _CHANGE_WORDS & set(tokenize(raw_query)):  # "UK GDP per capita change"
        concepts = [
            replace(g, alternatives=_GDP_PER_HEAD_GROWTH) if g.alternatives == _GDP_PER_HEAD else g
            for g in concepts
        ]
    # "How big is the German economy", "size of the US economy"
    if any(take((word,)) for word in _SIZE_WORDS):
        concepts = [
            replace(g, alternatives=_NOMINAL_GDP) if g.alternatives == _GDP else g for g in concepts
        ]
    for name, iso in _COUNTRY_PHRASES:
        while take(name):
            countries.setdefault(iso, _country_group(iso))
    # "US exports" in lower case; "tell us" and "give us" are not about America.
    if _LOWER_US_RE.search(raw_query) and take(("us",)):
        countries.setdefault("US", _country_group("US"))
    elif re.search(r"\bus\b", raw_query):
        take(("us",))
    codes, undecided = _country_codes(raw_query)
    for word in codes:
        if take((_stem(word.lower()),)):
            countries.setdefault(word, _country_group(word))

    # "Riksbank rate", "the Fed's current rate", "Thailand rates": the policy rate, unless another
    # word names a different one: "ECB lending rate" is found, "Fed lending rate" is reported.
    left = {t for t in tokens if t is not None} - _STEMMED_STOP
    if not concepts and "rate" in left and (of_central_bank or left <= _BANK_WORDS):
        tokens = [None if t in _BANK_WORDS else t for t in tokens]
        # "Bank of Japan 3 month rate" is a market rate.
        meant = _MARKET_RATES if any(map(_TENOR_TOKEN_RE.fullmatch, left)) else _CENTRAL_BANK_RATES
        concepts.append(QueryGroup(meant, 1.5, "concept", "policy rate"))

    for iso in EURO_AREA_MEMBERS & set(countries):
        countries[iso] = replace(countries[iso], monetary_union=_COUNTRY_TABLE["EA"])

    # "Mortgage interest rate" asks about mortgages, not about the policy rate as well. With an
    # unrelated measure ("inflation and interest rate") both are wanted.
    comparing = bool(_CONNECTORS & set(_TOKEN_RE.findall(raw_query.lower())))
    if not comparing and any(g.alternatives in _OTHER_RATES for g in concepts):
        concepts = [g for g in concepts if g.label != "interest rate"]
    # "UK annual growth" on its own is about the economy.
    about_something = concepts or any(
        t is not None and t not in _STEMMED_STOP | _STEMMED_WEAK | _GROWTH_ALONE for t in tokens
    )
    if not about_something and any(take((word,)) for word in ("growth", "growing")):
        concepts.append(
            QueryGroup(_phrases(("gdp", "gross domestic product")), 1.5, "concept", "growth")
        )
    qualifiers: list[QueryGroup] = []
    for phrase, meant, label in _QUALIFIER_PHRASES:
        while take(phrase):
            if all(g.alternatives != meant for g in qualifiers):
                qualifiers.append(QueryGroup(meant, 0.3, "qualifier", label))

    # "Growth rate" was taken as one phrase, yet a level is no answer to it.
    if {"growth", "growing"} & set(tokenize(raw_query)) and all(
        g.alternatives != _GROWTH.alternatives for g in qualifiers
    ):
        qualifiers.append(_GROWTH)
    # Elsewhere the bank rate is not the policy rate: Bangladesh has 4% and 9.5%.
    if (
        countries
        and "GB" not in countries
        and not of_central_bank
        and any(g.label == "bank rate" for g in concepts)
    ):
        left_out.append("bank rate")
    # Weightless: these are reported, but must not push an otherwise good match out.
    qualifiers += [QueryGroup((), 0.0, "qualifier", label) for label in (*undecided, *left_out)]

    groups = [*concepts, *countries.values(), *qualifiers]
    typed = {_stem(t): t for t in _TOKEN_RE.findall(raw_query.lower())}
    typed |= {"bothkind": "goods and services", "gdpshare": "% of GDP"}
    typed |= {
        t: f"{m.group(1)} {t[m.end(1) :]}"
        for t in tokens
        if t is not None and (m := _TENOR_TOKEN_RE.fullmatch(t))
    }
    words = [t for t in tokens if t is not None and t not in _STEMMED_STOP]
    groups += [
        QueryGroup(((tok,),), 0.4 if tok in _STEMMED_WEAK else 1.0, "word", typed.get(tok, tok))
        for tok in dict.fromkeys(words)
    ]
    return tuple(groups[:_MAX_GROUPS])


_CURRENCY_PHRASES = tuple(
    (phrase, meant[0][0]) for phrase, meant, _ in _CONCEPT_PHRASES if meant[0][0] in _CURRENCY_CODES
)


def reversed_pair(query: str, title: str) -> str | None:
    """Say so when a title quotes a currency pair the other way round from the question.

    "CHF to EUR" asks for euros per franc; "EUR/CHF" gives francs per euro.
    """
    pair = PAIR_RE.search(title)
    if pair is None:
        return None
    base, quote = pair.groups()
    tokens: list[str | None] = list(tokenize(query))
    asked: dict[str, int] = {}
    for phrase, code in _CURRENCY_PHRASES:
        at = _find(tokens, phrase)
        if at >= 0:
            tokens[at : at + len(phrase)] = [None] * len(phrase)
            asked.setdefault(code, at)
    first, second = asked.get(base.lower()), asked.get(quote.lower())
    if first is None or second is None:
        return None
    # "Dollars per pound" and "how many dollars to one pound" name the quoted currency first.
    quoted_first = re.search(r"\bper\b|\bhow many\b", query.lower()) is not None
    if quoted_first == (second < first):
        return None
    return f"{quote} to {base} (this is {quote} per {base})"


def countries_in(tokens: tuple[str, ...]) -> frozenset[str]:
    """Return the ISO codes of every country named in a title or keyword list."""
    return frozenset(
        iso
        for iso, names in _COUNTRY_TABLE.items()
        if any(_names_country(tokens, name) for name in names)
    )


_CONTAINING_NAMES = {
    name: tuple(n for n, other in _COUNTRY_PHRASES if other != iso and _find(n, name) >= 0)
    for name, iso in _COUNTRY_PHRASES
}


def _names_country(tokens: tuple[str, ...], name: tuple[str, ...]) -> bool:
    """Whether a text names this country, and not one whose name contains it (South Sudan)."""
    return _find(tokens, name) >= 0 and not any(
        _find(tokens, longer) >= 0 for longer in _CONTAINING_NAMES[name]
    )


def _find_near(tokens: tuple[str, ...], phrase: tuple[str, ...]) -> bool:
    """Whether the phrase's words appear in order with at most one word between them."""
    for start, token in enumerate(tokens):
        if token != phrase[0]:
            continue
        at = start
        for word in phrase[1:]:
            nearby = tokens[at + 1 : at + 3]
            if word not in nearby:
                break
            at += 1 + nearby.index(word)
        else:
            return True
    return False


_LEFT_OUT_WORDS = frozenset(
    _stem(w) for w in ("and", "energy", "food", "alcohol", "tobacco", "fuel", "housing", "banks")
)


def _without_exclusions(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Drop what a title says it leaves out: "excluding energy and food" is not about food."""
    kept: list[str] = []
    skipping = 0
    listing = False  # inside a list such as "excluding energy, food, alcohol and tobacco"
    for token in tokens:
        if token in {"excluding", "excl", "except", "without"}:
            skipping, listing = 3, True
        elif token == "non":  # "non-alcoholic"
            skipping = max(skipping, 1)
        elif skipping:
            skipping -= 1
        elif listing and token in _LEFT_OUT_WORDS:
            continue
        else:
            listing = False
            kept.append(token)
    return tuple(kept)


def _group_quality(group: QueryGroup, tokens: tuple[str, ...]) -> float:
    best = 0.0
    if group.kind == "country":  # whole names only: "Niger" is not the beginning of "Nigeria"
        return float(any(_names_country(tokens, name) for name in group.alternatives))
    for phrase in group.alternatives:
        if _find(tokens, phrase) >= 0:
            return 1.0
        if len(phrase) == 1 and len(phrase[0]) >= 4:
            if any(t.startswith(phrase[0]) for t in tokens):
                best = max(best, 0.5)
        elif len(phrase) > 1 and _find_near(tokens, phrase):
            best = max(best, 0.8)
    return best


def score(
    groups: Sequence[QueryGroup],
    tokens: tuple[str, ...],
    *,
    multi_country: bool,
) -> tuple[float, tuple[str, ...]]:
    """Return `(share of the query covered, labels of the parts not covered)`.

    A text about somewhere else scores zero. `multi_country` marks dataset names that normally
    span every country: a country the dataset does not name is then probably available as a
    dimension code, so it earns half credit but is still reported as not covered. Matching the
    country alone is not enough: at least half of the subject must match too.
    """
    total = sum(g.weight for g in groups)
    # With a recognised measure, leftover words are reported but cannot outvote it.
    has_concept = any(g.kind == "concept" for g in groups)
    topic_total = sum(
        g.weight for g in groups if g.kind == "concept" or (g.kind == "word" and not has_concept)
    )
    asked = [g for g in groups if g.kind == "country"]
    got = topic_got = 0.0
    missing: list[str] = []
    country_found = False
    is_policy = any(
        g.alternatives in _POLICY_MEANINGS and _group_quality(g, tokens) > 0 for g in groups
    )
    included = _without_exclusions(tokens)
    for group in groups:
        quality = _group_quality(group, included if group.kind == "word" else tokens)
        if quality == 0.0 and is_policy and group.monetary_union:
            quality = float(any(_find(tokens, name) >= 0 for name in group.monetary_union))
        # Weak words such as "rate" are filler; a qualifier never is.
        if quality == 0.0 and (group.weight >= 1.0 or group.kind == "qualifier"):
            missing.append(group.label)
        if group.kind == "country":
            country_found = country_found or quality > 0
        elif group.kind != "qualifier":
            topic_got += group.weight * quality if group.kind == "concept" or not has_concept else 0
        got += group.weight * quality
    if total <= 0 or topic_got < topic_total / 2:
        return 0.0, ()
    if asked and not country_found:
        if not multi_country or countries_in(tokens):
            return 0.0, ()
        got += 0.5 * sum(g.weight for g in asked)
    covered = got / total
    if has_concept and topic_got >= topic_total and (country_found or not asked):
        # An exact series beats any dataset name; more matched words still rank it higher.
        covered = max(covered, 0.6) if multi_country else 0.9 + covered / 10
    return covered, tuple(missing)


def _index_word(token: str) -> str:
    """Return what to look up: the index holds "10year" as two words or as "10Y"."""
    return _TENOR_TOKEN_RE.sub(r"\1", token)


def fts_expression(groups: Sequence[QueryGroup], *, require_all: bool) -> str:
    """Build a safe FTS5 MATCH expression (every token quoted, so operators stay literal)."""
    clauses: list[str] = []
    for group in groups:
        if group.kind in {"country", "qualifier"}:
            continue  # dataset names rarely carry these; scoring handles them
        alternatives: list[str] = []
        for phrase in group.alternatives:
            terms = [
                f'"{t[:-1] if len(t) > 3 and t.endswith("i") else t}"*'
                for t in map(_index_word, phrase)
            ]
            alternatives.append(terms[0] if len(terms) == 1 else f"({' AND '.join(terms)})")
        clauses.append(f"({' OR '.join(alternatives)})")
    if not clauses:
        clauses = [
            "(" + " OR ".join(f'"{t}"*' for p in g.alternatives for t in map(_index_word, p)) + ")"
            for g in groups
            if g.alternatives
        ]
    return (" AND " if require_all else " OR ").join(clauses)
