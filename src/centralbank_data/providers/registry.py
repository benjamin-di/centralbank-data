"""Explicit provider registration map validated against provider_definitions/*.toml."""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from importlib import resources
from typing import Any

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.providers.base import Provider, ProviderConfig, SeedSeriesDef
from centralbank_data.providers.ecb import EcbProvider
from centralbank_data.transport import Transport

ProviderFactory = Callable[[ProviderConfig, Transport], Provider]

PROVIDER_FACTORIES: dict[str, ProviderFactory] = {
    "ecb": EcbProvider,
}


def _parse_provider_toml(raw: dict[str, Any]) -> ProviderConfig:
    provider_sec = raw["provider"]
    sdmx_sec = raw["sdmx"]
    col_map_raw = raw.get("column_map", {})
    col_map = {k: tuple(v) for k, v in col_map_raw.items()}
    seeds = tuple(
        SeedSeriesDef(
            dataset=str(s["dataset"]),
            key=str(s["key"]),
            title=str(s["title"]),
            frequency=str(s["frequency"]),
            max_age_days=int(s["max_age_days"]),
            unit=str(s["unit"]) if s.get("unit") is not None else None,
        )
        for s in raw.get("seed_series", [])
    )
    return ProviderConfig(
        key=str(provider_sec["key"]),
        name=str(provider_sec["name"]),
        protocol=str(provider_sec["protocol"]),
        base_url=str(provider_sec["base_url"]),
        allowed_hosts=frozenset(str(h).lower() for h in provider_sec["allowed_hosts"]),
        dataflow_path=str(sdmx_sec["dataflow_path"]),
        dsd_path_template=str(sdmx_sec["dsd_path_template"]),
        data_path_template=str(sdmx_sec["data_path_template"]),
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
        seed_series=seeds,
    )


def load_provider_configs() -> dict[str, ProviderConfig]:
    """Load and validate all TOML definitions; fail if TOML and code registry disagree."""
    pkg = resources.files("centralbank_data.provider_definitions")
    configs: dict[str, ProviderConfig] = {}
    for entry in pkg.iterdir():
        if not entry.name.endswith(".toml"):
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
    return {k: PROVIDER_FACTORIES[k](configs[k], transport) for k in keys}
