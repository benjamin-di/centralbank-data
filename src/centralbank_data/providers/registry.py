"""Explicit provider registration map validated against provider_definitions/*.toml."""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from functools import lru_cache
from importlib import resources
from typing import Any

from centralbank_data.countries import ISO3, country_name
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.providers.base import Provider, ProviderConfig, SeedSeriesDef
from centralbank_data.providers.bde import BdeProvider
from centralbank_data.providers.bdp import BdpProvider
from centralbank_data.providers.bea import BeaProvider
from centralbank_data.providers.bis import BisProvider
from centralbank_data.providers.boe import BoeProvider
from centralbank_data.providers.ecb import EcbProvider
from centralbank_data.providers.fed import FedProvider
from centralbank_data.providers.nationalbanken import NationalbankenProvider
from centralbank_data.providers.ons import OnsProvider
from centralbank_data.providers.riksbank import RiksbankProvider
from centralbank_data.providers.snb import SnbProvider
from centralbank_data.transport import Transport

ProviderFactory = Callable[[ProviderConfig, Transport], Provider]

PROVIDER_FACTORIES: dict[str, ProviderFactory] = {
    "bbk": EcbProvider,
    "bde": BdeProvider,
    "bdp": BdpProvider,
    "bea": BeaProvider,
    "bis": BisProvider,
    "boe": BoeProvider,
    "ecb": EcbProvider,
    "estat": EcbProvider,
    "fed": FedProvider,
    "imf": EcbProvider,
    "nationalbanken": NationalbankenProvider,
    "nb": EcbProvider,
    "nbb": EcbProvider,
    "oecd": EcbProvider,
    "ons": OnsProvider,
    "riksbank": RiksbankProvider,
    "snb": SnbProvider,
}


def _expand_families(raw: dict[str, Any]) -> list[SeedSeriesDef]:
    """Expand `[[seed_family]]` tables: one series per country from a key and title template."""
    out: list[SeedSeriesDef] = []
    for fam in raw.get("seed_family", []):
        countries = fam["countries"]
        if isinstance(countries, str):  # "SG TH" for a publisher that uses ISO-3 codes
            countries = {iso: ISO3[iso] for iso in countries.split()}
        for iso, code in countries.items():
            last = str(code).rsplit(".", 1)[-1]  # the currency in "KR.KRW"
            out.append(
                SeedSeriesDef(
                    dataset=str(fam["dataset"]),
                    key=str(fam["key"]).format(code=code),
                    title=str(fam["title"]).format(
                        country=country_name(str(iso)), code=code, last=last
                    ),
                    frequency=str(fam["frequency"]),
                    max_age_days=int(fam["max_age_days"]),
                    unit=str(fam["unit"]).format(code=code, last=last),
                    keywords=str(fam.get("keywords", "")),
                    headline=bool(fam.get("headline", False)),
                    match=str(fam.get("match", "")).format(
                        country=country_name(str(iso)), code=code, last=last
                    ),
                )
            )
    return out


def _parse_provider_toml(raw: dict[str, Any]) -> ProviderConfig:
    provider_sec = raw["provider"]
    sdmx_sec = raw.get("sdmx", {})
    col_map_raw = raw.get("column_map", {})
    col_map = {k: tuple(v) for k, v in col_map_raw.items()}
    unit_code_map = {str(k): str(v) for k, v in raw.get("unit_code_map", {}).items()}
    seeds = tuple(
        SeedSeriesDef(
            dataset=str(s["dataset"]),
            key=str(s["key"]),
            title=str(s["title"]),
            frequency=str(s["frequency"]),
            max_age_days=int(s["max_age_days"]),
            unit=str(s["unit"]) if s.get("unit") is not None else None,
            keywords=str(s.get("keywords", "")),
            path=str(s.get("path", "")),
            headline=bool(s.get("headline", False)),
            match=str(s.get("match", "")),
            multiplier=int(s.get("multiplier", 0)),
        )
        for s in raw.get("seed_series", [])
    ) + tuple(_expand_families(raw))
    return ProviderConfig(
        key=str(provider_sec["key"]),
        name=str(provider_sec["name"]),
        protocol=str(provider_sec["protocol"]),
        base_url=str(provider_sec["base_url"]),
        allowed_hosts=frozenset(str(h).lower() for h in provider_sec["allowed_hosts"]),
        dataflow_path=str(sdmx_sec.get("dataflow_path", "")),
        dsd_path_template=str(sdmx_sec.get("dsd_path_template", "")),
        data_path_template=str(sdmx_sec.get("data_path_template", "")),
        data_format_params={
            str(k): str(v) for k, v in sdmx_sec.get("data_format_params", {}).items()
        },
        headers={str(k): str(v) for k, v in sdmx_sec.get("headers", {}).items()},
        delimiter=str(sdmx_sec.get("delimiter", ",")),
        has_key_col=bool(sdmx_sec.get("has_key_col", True)),
        column_map=col_map,
        missing_tokens=frozenset(str(t) for t in sdmx_sec.get("missing_tokens", [""])),
        lazy_catalog=bool(provider_sec.get("lazy_catalog", False)),
        canary_series_id=str(provider_sec["canary_series_id"]),
        source_url_template=str(provider_sec["source_url_template"]),
        fallback_host=str(provider_sec.get("fallback_host", "")),
        structure_format=str(sdmx_sec.get("structure_format", "xml21")),
        min_interval_seconds=(
            float(provider_sec["min_interval_seconds"])
            if provider_sec.get("min_interval_seconds") is not None
            else None
        ),
        unit_code_map=unit_code_map,
        seed_series=seeds,
        connect_timeout_seconds=provider_sec.get("connect_timeout_seconds"),
        timeout_seconds=(
            float(provider_sec["timeout_seconds"])
            if provider_sec.get("timeout_seconds") is not None
            else None
        ),
        key_layout=str(sdmx_sec.get("key_layout", "")),
        compact_params={str(k): str(v) for k, v in sdmx_sec.get("compact_params", {}).items()},
        source_urls={str(k): str(v) for k, v in raw.get("source_urls", {}).items()},
        dataset_aliases={str(k): str(v) for k, v in raw.get("dataset_aliases", {}).items()},
        dataset_names={str(k): str(v) for k, v in raw.get("dataset_names", {}).items()},
        unit_multipliers={str(k): int(v) for k, v in raw.get("unit_multipliers", {}).items()},
        complete_datasets=frozenset(str(d) for d in sdmx_sec.get("complete_datasets", [])),
        structure_references=str(sdmx_sec.get("structure_references", "children")),
        bad_key_status=int(sdmx_sec.get("bad_key_status", 400)),
        hidden_datasets=str(sdmx_sec.get("hidden_datasets", "")),
        trust_last_modified=bool(sdmx_sec.get("trust_last_modified", True)),
        multi_country=bool(provider_sec.get("multi_country", False)),
        live_paginated_schema=bool(provider_sec.get("live_paginated_schema", False)),
        supports_conditional_304=bool(provider_sec.get("supports_conditional_304", False)),
        batch_revalidation=bool(provider_sec.get("batch_revalidation", False)),
    )


@lru_cache(maxsize=1)
def load_provider_configs() -> dict[str, ProviderConfig]:
    """Load and validate all TOML definitions; fail if TOML and code registry disagree."""
    pkg = resources.files("centralbank_data.provider_definitions")
    configs: dict[str, ProviderConfig] = {}
    for entry in pkg.iterdir():
        if not entry.name.endswith(".toml") or entry.name.startswith("supervisory_"):
            continue
        raw = tomllib.loads(entry.read_text(encoding="utf-8"))
        cfg = _parse_provider_toml(raw)
        configs[cfg.key] = cfg

    toml_keys = set(configs.keys())
    code_keys = set(PROVIDER_FACTORIES.keys())
    if toml_keys != code_keys:
        raise CentralBankError(
            ErrorCode.INTERNAL_ERROR,
            f"Provider definition/registration mismatch: toml={sorted(toml_keys)} "
            f"code={sorted(code_keys)}",
        )
    return configs


def build_providers(
    transport: Transport,
    *,
    enabled: list[str] | None = None,
) -> dict[str, Provider]:
    """Instantiate enabled providers from validated TOML definitions."""
    configs = load_provider_configs()
    if enabled is not None:
        unknown = set(enabled) - set(configs.keys())
        if unknown:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unknown provider(s): {sorted(unknown)}. Available: {sorted(configs.keys())}",
            )
        keys = [k for k in sorted(configs.keys()) if k in enabled]
    else:
        keys = sorted(configs.keys())
    out: dict[str, Provider] = {}
    set_interval = getattr(transport, "set_host_interval", None)
    set_timeout = getattr(transport, "set_provider_timeout", None)
    for k in keys:
        cfg = configs[k]
        if cfg.min_interval_seconds is not None and callable(set_interval):
            for host in cfg.allowed_hosts:
                set_interval(host, cfg.min_interval_seconds)
        if cfg.timeout_seconds is not None and callable(set_timeout):
            set_timeout(k, cfg.timeout_seconds, connect=cfg.connect_timeout_seconds)
        out[k] = PROVIDER_FACTORIES[k](cfg, transport)
    return out
