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

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_TENOR_RE = re.compile(r"\b(\d{1,2})\s*-?\s*(y|yr|yrs|m|mo)\b")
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
            "core cpi",
            "core hicp",
            "underlying inflation",
        ),
        ("core inflation", "excluding energy"),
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
            "federal funds rate",
            "fed funds",
            "key rate",
            "official rate",
            "policy rate",
            "repo rate",
            "interest rate",
        ),
        ("policy rate", "bank rate", "deposit facility rate"),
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
    unit = "month" if match.group(2) in {"m", "mo"} else "year"
    return f"{match.group(1)} {unit}"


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
    (("annual", "yearly"), ("annual", "yoy")),
    (("quarterly",), ("quarterly",)),
    (("monthly",), ("monthly",)),
    (("weekly",), ("weekly",)),
    (("daily",), ("daily",)),
    (("average",), ("average",)),
    (("number of", "numbers of", "number"), ("number",)),
    (("index",), ("index",)),
    (("level",), ("level",)),
)

_CURRENCY_CODES = frozenset(
    phrase for typed, meant in _CONCEPTS for phrase in typed if (phrase,) == meant
) | {"usd", "eur", "gbp"}
_CURRENCY_PAIR_RE = re.compile(r"\b([a-z]{3})([a-z]{3})\b")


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


def tokenize(text: str) -> tuple[str, ...]:
    """Lower-case, split 'EURSEK', expand tenors ('10y' -> '10 year') and fold plurals."""
    lowered = _CURRENCY_PAIR_RE.sub(_split_currency_pair, _plain(text).lower())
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
_CORE_INFLATION = next(meant for _, meant, label in _CONCEPT_PHRASES if label == "core inflation")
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

_IMPLIED_COUNTRY: tuple[tuple[tuple[str, ...], str], ...] = (
    (("fed", "fund"), "US"),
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


_CONNECTORS = frozenset({"and", "or", "vs", "versus", "with", "to"})
_PREPOSITIONS = frozenset({"of", "for", "from", "in"})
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


def _names_country(words: Sequence[str]) -> bool:
    """Whether these words name a country without relying on a code that is also a word."""
    tokens = tokenize(" ".join(w for w in words if w not in _WORDLIKE_CODES))
    return (
        any(w in COUNTRIES and w not in _WORDLIKE_CODES for w in words)
        or bool(countries_in(tokens))
        or any(_find(tokens, phrase) >= 0 for phrase, _ in _IMPLIED_COUNTRY)
    )


def _is_code(word: str) -> bool:
    return len(word) == 2 and word.isupper() and word in COUNTRIES


def _means_country(words: Sequence[str], at: int, *, keywords_only: bool, capitals: bool) -> bool:
    """Whether the code at this position of a clause is a country and not an English word."""
    word, closing = words[at], at == len(words) - 1
    if word not in _WORDLIKE_CODES or len(words) == 1:
        return True
    if closing and words[at - 1].lower() in _PREPOSITIONS:  # "GDP of IT"
        return True
    if not capitals:  # someone chose to type this word in capitals
        inside = 0 < at and not closing
        return not (
            (word in {"IN", "AT"} and inside)
            or (word == "IS" and at > 0 and words[at - 1].lower() in _QUESTION_WORDS)
        )
    if not keywords_only:
        return False
    if at == 0:
        return word not in {"IS", "MY"}  # "IS GDP ..." and "MY MORTGAGE ..." start sentences
    if closing:
        return True
    beside = [_is_code(words[at - 1]), _is_code(words[at + 1])]
    return any(beside) if word in {"IT", "NO"} else all(beside)  # "DE IT FR GDP"


def _country_codes(raw_query: str) -> tuple[list[str], list[str]]:
    """Return `(codes meant as countries, codes too ambiguous to decide)`.

    "IT", "IN" or "NO" may also be words. Each side of a comparison or list is judged alone, so
    "IT GDP VS DE GDP" asks about two countries. In a query typed in capitals such a code counts
    as a country only among nothing but measures and countries: "GDP IS" does, "GDP IS GOING UP"
    does not. A code taken as a word is reported as undecided, unless its side of the comparison
    names another country and it cannot be part of a list.
    """
    capitals = raw_query.isupper()
    clauses: list[list[str]] = [[]]
    for word in re.findall(r"[A-Za-z0-9]+|[,;/&+%]", _plain(raw_query)):
        if word in ",;/&+" or word.lower() in _CLAUSE_BREAKS:
            clauses.append([])
        else:
            clauses[-1].append(word)
    codes: list[str] = []
    undecided: list[str] = []
    for words in clauses:
        rest = tokenize(" ".join(w for w in words if not _is_code(w)))
        keywords_only = all(token in _MEASURE_WORDS or token[0].isdigit() for token in rest)
        for at, word in enumerate(words):
            if not _is_code(word):
                continue
            if _means_country(words, at, keywords_only=keywords_only, capitals=capitals):
                codes.append(word)
            elif (
                word in {"IT", "NO"}
                or (word != "IN" and any(_is_code(w) for w in words[max(0, at - 1) : at + 2 : 2]))
                or not _names_country(words)
            ):
                undecided.append(word)
    return codes, [w for w in dict.fromkeys(undecided) if w not in codes]


def parse_query(raw_query: str) -> tuple[QueryGroup, ...]:
    """Split a query into concept, country, and plain-word groups."""
    raw_query = raw_query[:_MAX_QUERY_CHARS]
    tokens: list[str | None] = list(tokenize(raw_query))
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

    # Published core inflation leaves out energy and food together; one alone is a different measure.
    left_out: list[str] = []
    for phrase, only in _LEFT_OUT_PHRASES:
        if take(phrase):
            concepts = [QueryGroup(_CORE_INFLATION, 1.5, "concept", "core inflation")]
            left_out += [only] if only else []

    for phrase, meant, label in _CONCEPT_PHRASES:
        while take(phrase):
            if all(g.alternatives != meant for g in concepts):
                concepts.append(QueryGroup(meant, 1.5, "concept", label))

    for name, iso in _COUNTRY_PHRASES:
        while take(name):
            countries.setdefault(iso, _country_group(iso))
    codes, undecided = _country_codes(raw_query)
    for word in codes:
        if take((_stem(word.lower()),)):
            countries.setdefault(word, _country_group(word))

    for iso in EURO_AREA_MEMBERS & set(countries):
        countries[iso] = replace(countries[iso], monetary_union=_COUNTRY_TABLE["EA"])

    # "Mortgage interest rate" asks about mortgages, not about the policy rate as well. With an
    # unrelated measure ("inflation and interest rate") both are wanted.
    comparing = bool(_CONNECTORS & set(_TOKEN_RE.findall(raw_query.lower())))
    if not comparing and any(g.alternatives in _OTHER_RATES for g in concepts):
        concepts = [g for g in concepts if g.label != "interest rate"]
    qualifiers: list[QueryGroup] = []
    for phrase, meant, label in _QUALIFIER_PHRASES:
        while take(phrase):
            if all(g.alternatives != meant for g in qualifiers):
                qualifiers.append(QueryGroup(meant, 0.3, "qualifier", label))

    # Weightless: these are reported, but must not push an otherwise good match out.
    qualifiers += [QueryGroup((), 0.0, "qualifier", label) for label in (*undecided, *left_out)]

    groups = [*concepts, *countries.values(), *qualifiers]
    typed = {_stem(t): t for t in _TOKEN_RE.findall(raw_query.lower())}
    words = [t for t in tokens if t is not None and t not in _STEMMED_STOP]
    groups += [
        QueryGroup(((tok,),), 0.4 if tok in _STEMMED_WEAK else 1.0, "word", typed.get(tok, tok))
        for tok in dict.fromkeys(words)
    ]
    return tuple(groups[:_MAX_GROUPS])


def countries_in(tokens: tuple[str, ...]) -> frozenset[str]:
    """Return the ISO codes of every country named in a title or keyword list."""
    return frozenset(
        iso
        for iso, names in _COUNTRY_TABLE.items()
        if any(_find(tokens, name) >= 0 for name in names)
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


def _without_exclusions(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Drop what a title says it leaves out: "excluding energy and food" is not about food."""
    kept: list[str] = []
    skipping = 0
    for token in tokens:
        if token in {"excluding", "excl", "except", "without"}:
            skipping = 3
        elif skipping:
            skipping -= 1
        else:
            kept.append(token)
    return tuple(kept)


def _group_quality(group: QueryGroup, tokens: tuple[str, ...]) -> float:
    best = 0.0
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


def fts_expression(groups: Sequence[QueryGroup], *, require_all: bool) -> str:
    """Build a safe FTS5 MATCH expression (every token quoted, so operators stay literal)."""
    clauses: list[str] = []
    for group in groups:
        if group.kind in {"country", "qualifier"}:
            continue  # dataset names rarely carry these; scoring handles them
        alternatives: list[str] = []
        for phrase in group.alternatives:
            terms = [f'"{t[:-1] if len(t) > 3 and t.endswith("i") else t}"*' for t in phrase]
            alternatives.append(terms[0] if len(terms) == 1 else f"({' AND '.join(terms)})")
        clauses.append(f"({' OR '.join(alternatives)})")
    if not clauses:
        clauses = [
            "(" + " OR ".join(f'"{t}"*' for p in g.alternatives for t in p) + ")"
            for g in groups
            if g.alternatives
        ]
    return (" AND " if require_all else " OR ").join(clauses)
