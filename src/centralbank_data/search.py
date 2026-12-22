"""Plain-English query understanding for curated series and dataset names.

A query becomes groups of interchangeable phrases ("uk" ~ "united kingdom", "cpi" ~ "inflation").
Hits are ranked by how much of the query they cover, so one unmatched word no longer hides every
result.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

from centralbank_data.countries import COUNTRIES

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_TENOR_RE = re.compile(r"\b(\d{1,2})\s*-?\s*(y|yr|yrs|m|mo)\b")
_MAX_GROUPS = 12

_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "at",
        "current",
        "currently",
        "data",
        "do",
        "does",
        "figure",
        "figures",
        "for",
        "from",
        "give",
        "how",
        "in",
        "is",
        "latest",
        "level",
        "me",
        "most",
        "much",
        "now",
        "number",
        "numbers",
        "of",
        "on",
        "over",
        "recent",
        "series",
        "show",
        "statistics",
        "the",
        "time",
        "to",
        "today",
        "vs",
        "versus",
        "what",
        "whats",
        "which",
        "with",
    ]
)
# Words that appear in most titles and therefore say little about relevance.
_WEAK_TOKENS = frozenset({"rate", "year", "month", "index", "total", "bank", "level", "annual"})

# Each entry: phrases people type -> phrases that satisfy them in a title or keyword list.
_CONCEPTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("core inflation", "core cpi", "core hicp", "underlying inflation"),
        ("core inflation", "excluding energy"),
    ),
    (
        ("consumer price index", "consumer prices", "inflation", "cpi", "hicp"),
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
        ("home loan", "house loan", "housing loan", "mortgage"),
        ("mortgage", "house purchase"),
    ),
    (
        (
            "real estate price",
            "house price",
            "housing price",
            "home price",
            "property price",
            "dwelling price",
        ),
        ("house price", "property price", "dwelling price"),
    ),
    (("jobless rate", "unemployment rate", "jobless", "unemployment"), ("unemployment",)),
    (
        ("gross domestic product", "economic growth", "gdp growth", "gdp"),
        ("gdp", "gross domestic product"),
    ),
    (
        (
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
    (("money supply", "broad money"), ("broad money", "money supply")),
    (
        ("non performing loan ratio", "non performing loan", "npl ratio", "npl"),
        ("npl", "non performing"),
    ),
    (("return on equity", "roe"), ("return on equity",)),
    (("net interest margin", "nim"), ("net interest margin",)),
    (("liquidity coverage ratio", "lcr"), ("liquidity coverage",)),
    (("us dollar", "dollar", "usd"), ("usd", "dollar")),
    (("pound sterling", "sterling", "pound", "gbp"), ("gbp", "sterling", "pound")),
    (("euro", "eur"), ("eur", "euro")),
    (("japanese yen", "yen", "jpy"), ("jpy", "yen")),
    (("swiss franc", "franc", "chf"), ("chf", "franc")),
    (("renminbi", "yuan", "rmb", "cny"), ("cny", "yuan", "renminbi")),
    (("swedish krona", "sek"), ("sek", "swedish krona")),
    (("norwegian krone", "nok"), ("nok", "norwegian krone")),
    (("danish krone", "dkk"), ("dkk", "danish krone")),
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


def tokenize(text: str) -> tuple[str, ...]:
    """Lower-case, expand tenors ('10y' -> '10 year') and fold plurals."""
    lowered = _TENOR_RE.sub(_expand_tenors, text.lower())
    return tuple(_stem(t) for t in _TOKEN_RE.findall(lowered))


@dataclass(frozen=True, slots=True)
class QueryGroup:
    """One idea in the query and every phrase that satisfies it."""

    alternatives: tuple[tuple[str, ...], ...]
    weight: float
    kind: Literal["concept", "country", "word"]
    country: str | None = None


def _phrases(raw: Iterable[str]) -> tuple[tuple[str, ...], ...]:
    return tuple(dict.fromkeys(tokenize(p) for p in raw))


_CONCEPT_TABLE = tuple((_phrases(typed), _phrases(meant)) for typed, meant in _CONCEPTS)
_COUNTRY_TABLE = {iso: _phrases(names) for iso, names in COUNTRIES.items()}
_STEMMED_WEAK = frozenset(_stem(t) for t in _WEAK_TOKENS)
_STEMMED_STOP = frozenset(_stem(t) for t in _STOPWORDS)

_IMPLIED_COUNTRY: tuple[tuple[tuple[str, ...], str], ...] = (
    (("fed", "fund"), "US"),
    (("federal", "fund"), "US"),
    (("gilt",), "GB"),
    (("bund",), "DE"),
    (("btp",), "IT"),
    (("oat",), "FR"),
)


def _find(tokens: Sequence[str | None], phrase: tuple[str, ...]) -> int:
    n = len(phrase)
    for i in range(len(tokens) - n + 1):
        if tuple(tokens[i : i + n]) == phrase:
            return i
    return -1


def parse_query(raw_query: str) -> tuple[QueryGroup, ...]:
    """Split a query into concept, country, and plain-word groups."""
    tokens: list[str | None] = list(tokenize(raw_query))
    groups: list[QueryGroup] = []

    def take(phrase: tuple[str, ...]) -> bool:
        at = _find(tokens, phrase)
        if at < 0:
            return False
        tokens[at : at + len(phrase)] = [None] * len(phrase)
        return True

    # Institutions name a country but contain weak words; consume them whole.
    if take(("bank", "of", "england")):
        groups.append(QueryGroup(_COUNTRY_TABLE["GB"], 1.5, "country", "GB"))
    # Some instruments name both a country and a measure; leave the words for the measure.
    for phrase, iso in _IMPLIED_COUNTRY:
        if _find(tokens, phrase) >= 0 and iso not in {g.country for g in groups}:
            groups.append(QueryGroup(_COUNTRY_TABLE[iso], 1.5, "country", iso))
    concept_phrases = sorted(
        ((phrase, meant) for typed, meant in _CONCEPT_TABLE for phrase in typed),
        key=lambda item: -len(item[0]),
    )
    seen_meanings: set[tuple[tuple[str, ...], ...]] = set()
    for phrase, meant in concept_phrases:
        while take(phrase):
            if meant not in seen_meanings:
                seen_meanings.add(meant)
                groups.append(QueryGroup(meant, 1.5, "concept"))

    # Upper-case ISO-2 codes are countries; lower-case 'it', 'no', 'is' are words.
    for word in re.findall(r"\b[A-Z]{2}\b", raw_query):
        if word in _COUNTRY_TABLE and take((_stem(word.lower()),)):
            groups.append(QueryGroup(_COUNTRY_TABLE[word], 1.5, "country", word))

    seen_countries = {g.country for g in groups if g.country}
    for iso, names in _COUNTRY_TABLE.items():
        for name in sorted(names, key=len, reverse=True):
            while take(name):
                if iso not in seen_countries:
                    seen_countries.add(iso)
                    groups.append(QueryGroup(names, 1.5, "country", iso))

    seen_words: set[str] = set()
    for tok in tokens:
        if tok is None or tok in _STEMMED_STOP or tok in seen_words:
            continue
        seen_words.add(tok)
        weight = 0.4 if tok in _STEMMED_WEAK else 1.0
        groups.append(QueryGroup(((tok,),), weight, "word"))
    return tuple(groups[:_MAX_GROUPS])


def countries_in(tokens: tuple[str, ...]) -> frozenset[str]:
    """Return the ISO codes of every country named in a title or keyword list."""
    return frozenset(
        iso
        for iso, names in _COUNTRY_TABLE.items()
        if any(_find(tokens, name) >= 0 for name in names)
    )


def _group_quality(group: QueryGroup, tokens: tuple[str, ...]) -> float:
    best = 0.0
    for phrase in group.alternatives:
        if _find(tokens, phrase) >= 0:
            return 1.0
        if len(phrase) == 1 and len(phrase[0]) >= 4:
            if any(t.startswith(phrase[0]) for t in tokens):
                best = max(best, 0.5)
        elif len(phrase) > 1 and all(p in tokens for p in phrase):
            best = max(best, 0.8)
    return best


def score(
    groups: Sequence[QueryGroup],
    tokens: tuple[str, ...],
    *,
    multi_country: bool,
) -> float:
    """Return the weighted share (0..1) of the query this text covers.

    `multi_country` marks dataset names that normally span every country: a country the dataset
    does not name is then probably available as a dimension code, and earns half credit.
    Matching the country alone is not enough: at least half of the subject must match too.
    """
    total = sum(g.weight for g in groups)
    if total <= 0:
        return 0.0
    got = topic_got = 0.0
    topic_total = sum(g.weight for g in groups if g.kind != "country")
    named: frozenset[str] | None = None
    for group in groups:
        quality = _group_quality(group, tokens)
        if quality == 0.0 and group.kind == "country":
            named = countries_in(tokens) if named is None else named
            if named:
                return 0.0  # explicitly about somewhere else
            quality = 0.5 if multi_country else 0.0
        got += group.weight * quality
        if group.kind != "country":
            topic_got += group.weight * quality
    if topic_got < topic_total / 2:
        return 0.0
    return got / total


def fts_expression(groups: Sequence[QueryGroup], *, require_all: bool) -> str:
    """Build a safe FTS5 MATCH expression (every token quoted, so operators stay literal)."""
    clauses: list[str] = []
    for group in groups:
        if group.kind == "country":
            continue  # dataset names rarely list countries; scoring handles them
        alternatives: list[str] = []
        for phrase in group.alternatives:
            terms = [f'"{t[:-1] if len(t) > 3 and t.endswith("i") else t}"*' for t in phrase]
            alternatives.append(terms[0] if len(terms) == 1 else f"({' AND '.join(terms)})")
        clauses.append(f"({' OR '.join(alternatives)})")
    if not clauses:
        clauses = [
            "(" + " OR ".join(f'"{t}"*' for p in g.alternatives for t in p) + ")" for g in groups
        ]
    return (" AND " if require_all else " OR ").join(clauses)
