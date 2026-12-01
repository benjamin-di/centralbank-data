"""Tier 1 bank-level supervisory data models."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

ExerciseFamily = Literal["te", "st", "ssm"]
SupervisoryDataset = Literal["transparency", "eba_stress_test", "ssm_stress_test"]
MetricDataset = Literal["transparency", "eba_stress_test"]
MetricUnit = Literal["eur_mn", "ratio", "code", "count", "unknown"]
BreakdownPreset = Literal[
    "sovereign_by_country",
    "credit_by_exposure",
    "npe_by_status",
    "nace",
    "st_credit_by_stage",
]
SortBy = Literal["default", "amount_desc"]


@dataclass(frozen=True, slots=True)
class ReleaseFileSpec:
    """One pinned upstream supervisory release file."""

    kind: str
    url: str
    size_bytes: int
    sha256: str
    max_bytes: int
    tier: int = 1


@dataclass(frozen=True, slots=True)
class ExerciseSpec:
    """One pinned supervisory exercise in the Tier 1 manifest."""

    exercise: str
    family: ExerciseFamily
    dataset: SupervisoryDataset
    year: int
    files: tuple[ReleaseFileSpec, ...]
    llp_delta_sign: str | None = None


@dataclass(frozen=True, slots=True)
class SupervisoryManifest:
    """Loaded release manifest with allowed hosts and pinned exercises."""

    allowed_hosts: frozenset[str]
    exercises: dict[str, ExerciseSpec]


@dataclass(frozen=True, slots=True)
class SyncResult:
    """Outcome of syncing one supervisory exercise."""

    exercise: str
    dataset: SupervisoryDataset
    files_synced: int
    rows_loaded: int
    skipped_unchanged: bool
    synced_at: str


@dataclass(frozen=True, slots=True)
class ExerciseStatus:
    """Sync state of a single manifest exercise."""

    exercise: str
    dataset: SupervisoryDataset
    synced: bool
    row_count: int
    synced_at: str | None
    synced_kinds: tuple[str, ...] = ()
    tier2_synced_kinds: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class SupervisoryStatus:
    """Manifest-vs-synced summary for supervisory.sqlite."""

    db_path: str
    manifest_exercises: tuple[str, ...]
    synced_exercises: tuple[str, ...]
    exercises: tuple[ExerciseStatus, ...]
    db_size_mb: float = 0.0


@dataclass(frozen=True, slots=True)
class BankHit:
    """Matched bank/institution from the supervisory registry."""

    bank_id: int
    canonical_lei: str
    name: str
    country: str
    nsa: str | None
    kind: str
    historical_leis: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MetricInfo:
    """Metadata for a supervisory metric (EBA TE or ST item)."""

    dataset: MetricDataset
    exercise: str
    item_code: str
    template: str
    category: str
    label: str
    unit: str
    prev_items: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class BankFactRow:
    """Normalized bank-level supervisory fact across TE, EBA ST, and ECB SSM ST."""

    exercise: str
    dataset: SupervisoryDataset
    bank_id: int | None
    canonical_lei: str | None
    bank_name: str
    country: str | None = None
    period: int | None = None
    item_code: str | None = None
    metric_label: str | None = None
    unit: str | None = None
    domain: str | None = None
    scenario: str | None = None
    value_num: float | None = None
    value_text: str | None = None
    n_quarters: int | None = None
    fin_year_end: int | None = None
    is_default_slice: bool | None = None
    dimensions: dict[str, int] | None = None
    dimension_labels: dict[str, str] | None = None
    npl_ratio: float | None = None
    npl_ratio_formula: str | None = None
    # ECB SSM stress test fields
    bank_key: str | None = None
    sample: str | None = None
    max_cet1_depletion_fl: str | None = None
    min_cet1_fl: str | None = None
    min_lr_fl: str | None = None
    max_cet1_depletion_tr: str | None = None
    min_cet1_tr: str | None = None
    min_lr_tr: str | None = None
    cet1_ratio_start: float | None = None
    crr3_effect_fl: float | None = None
    crr3_effect_tr: float | None = None
    cet1_capital_eur_mn: float | None = None
    lr_start: float | None = None
    nii_eur_mn: float | None = None
    llp_eur_mn: float | None = None
    pnl_eur_mn: float | None = None
    delta_nii_pp: float | None = None
    delta_llp_pp: float | None = None
    delta_pnl_pp: float | None = None
    llp_delta_sign: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize non-None fields (preserving explicit null value_num when set for TE/ST)."""
        out: dict[str, Any] = {
            "exercise": self.exercise,
            "dataset": self.dataset,
            "bank_name": self.bank_name,
        }
        if self.bank_id is not None:
            out["bank_id"] = self.bank_id
        if self.canonical_lei is not None:
            out["canonical_lei"] = self.canonical_lei
        if self.country is not None:
            out["country"] = self.country
        if self.dataset in ("transparency", "eba_stress_test"):
            if self.period is not None:
                out["period"] = self.period
            if self.item_code is not None:
                out["item_code"] = self.item_code
            if self.metric_label is not None:
                out["metric_label"] = self.metric_label
            if self.unit is not None:
                out["unit"] = self.unit
            if self.domain is not None:
                out["domain"] = self.domain
            if self.scenario is not None:
                out["scenario"] = self.scenario
            out["value_num"] = self.value_num
            if self.value_text is not None:
                out["value_text"] = self.value_text
            if self.n_quarters is not None:
                out["n_quarters"] = self.n_quarters
            if self.fin_year_end is not None:
                out["fin_year_end"] = self.fin_year_end
            if self.is_default_slice is not None:
                out["is_default_slice"] = self.is_default_slice
            if self.dimensions:
                out["dimensions"] = self.dimensions
            if self.dimension_labels:
                out["dimension_labels"] = self.dimension_labels
            if self.npl_ratio is not None:
                out["npl_ratio"] = self.npl_ratio
            if self.npl_ratio_formula is not None:
                out["npl_ratio_formula"] = self.npl_ratio_formula
        else:
            for field_name in (
                "bank_key",
                "sample",
                "max_cet1_depletion_fl",
                "min_cet1_fl",
                "min_lr_fl",
                "max_cet1_depletion_tr",
                "min_cet1_tr",
                "min_lr_tr",
                "cet1_ratio_start",
                "crr3_effect_fl",
                "crr3_effect_tr",
                "cet1_capital_eur_mn",
                "lr_start",
                "nii_eur_mn",
                "llp_eur_mn",
                "pnl_eur_mn",
                "delta_nii_pp",
                "delta_llp_pp",
                "delta_pnl_pp",
                "llp_delta_sign",
            ):
                val = getattr(self, field_name)
                if val is not None:
                    out[field_name] = val
        return out


@dataclass(frozen=True, slots=True)
class BankFactsResult:
    """Query result from SupervisoryService.get_facts()."""

    dataset: SupervisoryDataset
    exercise: str | None
    synced: bool
    returned: int
    truncated: bool
    rows: tuple[BankFactRow, ...]
    notes: str | None = None
