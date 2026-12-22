"""Country names and aliases shared by curated series definitions and search."""

from __future__ import annotations

# ISO-2 (plus EA for the euro area) -> display name, then lower-case search aliases.
COUNTRIES: dict[str, tuple[str, ...]] = {
    "EA": ("Euro Area", "eurozone", "euro zone", "emu"),
    "AT": ("Austria", "austrian"),
    "AU": ("Australia", "australian", "rba"),
    "BE": ("Belgium", "belgian"),
    "CA": ("Canada", "canadian"),
    "CH": ("Switzerland", "swiss", "snb"),
    "CN": ("China", "chinese", "pboc"),
    "CY": ("Cyprus", "cypriot"),
    "CZ": ("Czech Republic", "czechia", "czech", "cnb"),
    "DE": ("Germany", "german"),
    "DK": ("Denmark", "danish", "danmark"),
    "ES": ("Spain", "spanish"),
    "FI": ("Finland", "finnish"),
    "FR": ("France", "french"),
    "GB": (
        "United Kingdom",
        "uk",
        "britain",
        "british",
        "england",
        "boe",
    ),
    "GR": ("Greece", "greek"),
    "HK": ("Hong Kong", "hkma"),
    "HU": ("Hungary", "hungarian", "mnb"),
    "IE": ("Ireland", "irish"),
    "IS": ("Iceland", "icelandic"),
    "IT": ("Italy", "italian"),
    "JP": ("Japan", "japanese", "boj"),
    "NL": ("Netherlands", "dutch", "holland"),
    "NO": ("Norway", "norwegian", "norges"),
    "PL": ("Poland", "polish", "nbp"),
    "PT": ("Portugal", "portuguese"),
    "RO": ("Romania", "romanian", "bnr"),
    "SE": ("Sweden", "swedish", "riksbank"),
    "US": ("United States", "usa", "american", "america", "fed", "federal reserve", "fomc"),
}


def country_name(iso2: str) -> str:
    """Return the display name for an ISO-2/area code (or the code itself when unmapped)."""
    entry = COUNTRIES.get(iso2.upper())
    return entry[0] if entry else iso2.upper()
