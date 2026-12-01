"""Manifest and reviewed unit-map loaders for Tier 1 supervisory datasets."""

from __future__ import annotations

import tomllib
from functools import lru_cache
from importlib import resources
from typing import Any, cast

from centralbank_data.supervisory.models import (
    ExerciseFamily,
    ExerciseSpec,
    ReleaseFileSpec,
    SupervisoryDataset,
    SupervisoryManifest,
)


@lru_cache(maxsize=1)
def load_supervisory_manifest() -> SupervisoryManifest:
    """Load the pinned Tier 1 supervisory release manifest from package TOML."""
    pkg = resources.files("centralbank_data.provider_definitions")
    raw: dict[str, Any] = tomllib.loads(
        pkg.joinpath("supervisory_releases.toml").read_text(encoding="utf-8")
    )
    allowed_hosts = frozenset(str(h).lower() for h in raw["allowed_hosts"])
    exercises: dict[str, ExerciseSpec] = {}
    for ex_key, ex_data in raw["exercises"].items():
        files = tuple(
            ReleaseFileSpec(
                kind=str(f["kind"]),
                url=str(f["url"]),
                size_bytes=int(f.get("size_bytes", 0)),
                sha256=str(f.get("sha256", "")).lower(),
                max_bytes=int(f["max_bytes"]),
                tier=int(f.get("tier", 1)),
            )
            for f in ex_data["files"]
        )
        exercises[str(ex_key)] = ExerciseSpec(
            exercise=str(ex_key),
            family=cast(ExerciseFamily, str(ex_data["family"])),
            dataset=cast(SupervisoryDataset, str(ex_data["dataset"])),
            year=int(ex_data["year"]),
            files=files,
            llp_delta_sign=(
                str(ex_data["llp_delta_sign"]) if ex_data.get("llp_delta_sign") else None
            ),
        )
    return SupervisoryManifest(allowed_hosts=allowed_hosts, exercises=exercises)


class SupervisoryUnitMap:
    """Explicit reviewed unit resolver (exact -> 5-digit suffix -> template default; NO regex)."""

    def __init__(
        self,
        exact: dict[str, str],
        suffix: dict[str, str],
        template_defaults: dict[str, str],
    ) -> None:
        self._exact = exact
        self._suffix = suffix
        self._template_defaults = template_defaults

    def resolve(self, item_code: str, *, template: str = "") -> str:
        """Resolve unit ('eur_mn' | 'ratio' | 'code' | 'count' | 'unknown') without label regex."""
        code = item_code.strip()
        if code in self._exact:
            return self._exact[code]
        if len(code) == 7 and code.isdigit():
            suf = code[2:]
            if suf in self._suffix:
                return self._suffix[suf]
        tpl = template.strip().lower()
        if tpl and tpl in self._template_defaults:
            return self._template_defaults[tpl]
        return "unknown"


@lru_cache(maxsize=1)
def load_supervisory_units() -> SupervisoryUnitMap:
    """Load the reviewed explicit unit classification map from package TOML."""
    pkg = resources.files("centralbank_data.provider_definitions")
    raw: dict[str, Any] = tomllib.loads(
        pkg.joinpath("supervisory_units.toml").read_text(encoding="utf-8")
    )
    exact = {str(k): str(v) for k, v in raw.get("exact", {}).items()}
    suffix = {str(k): str(v) for k, v in raw.get("suffix", {}).items()}
    tpl_defaults = {str(k).lower(): str(v) for k, v in raw.get("template_defaults", {}).items()}
    return SupervisoryUnitMap(exact=exact, suffix=suffix, template_defaults=tpl_defaults)
