"""Synchronous SupervisoryService facade for Tier 1 bank-level supervisory data."""

from __future__ import annotations

import datetime
import hashlib
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.supervisory.ingest import (
    ingest_exercise_payloads,
    ingest_tier2_file,
    select_exercises_to_sync,
)
from centralbank_data.supervisory.manifest import load_supervisory_manifest, load_supervisory_units
from centralbank_data.supervisory.models import (
    BankFactsResult,
    BankHit,
    BreakdownPreset,
    MetricDataset,
    MetricInfo,
    ReleaseFileSpec,
    SortBy,
    SupervisoryDataset,
    SupervisoryManifest,
    SupervisoryStatus,
    SyncResult,
)
from centralbank_data.supervisory.store import SupervisoryStore
from centralbank_data.transport import Transport

GRANULAR_KIND_ALIASES: dict[str, tuple[str, ...]] = {
    "sov": ("tr_sov",),
    "tr_sov": ("tr_sov",),
    "cre": ("tr_cre",),
    "tr_cre": ("tr_cre",),
    "st_cre": ("tra_cre_irb", "tra_cre_sta"),
    "tra_cre_irb": ("tra_cre_irb",),
    "tra_cre_sta": ("tra_cre_sta",),
}


def _resolve_granular_kinds(granular_kinds: Sequence[str] | None) -> set[str] | None:
    if granular_kinds is None:
        return None
    resolved: set[str] = set()
    for raw in granular_kinds:
        key = raw.strip().lower()
        if not key:
            continue
        mapped = GRANULAR_KIND_ALIASES.get(key)
        if mapped is None:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Unknown granular dataset kind {raw!r}. "
                f"Expected one of: {sorted(GRANULAR_KIND_ALIASES.keys())}",
            )
        resolved.update(mapped)
    return resolved or None


class SupervisoryService:
    """Library-first service for EBA Transparency, EBA Stress Test, and ECB SSM Stress Test."""

    def __init__(
        self,
        cache_dir: Path | None = None,
        *,
        transport: Transport | None = None,
        clock: Callable[[], datetime.datetime] | None = None,
        manifest: SupervisoryManifest | None = None,
    ) -> None:
        self._owns_transport = transport is None
        self._transport = transport or Transport()
        self._clock = clock or (lambda: datetime.datetime.now(datetime.UTC))
        self._manifest = manifest or load_supervisory_manifest()
        self._units = load_supervisory_units()
        self._store = SupervisoryStore(cache_dir=cache_dir, clock=self._clock)

    @property
    def db_path(self) -> Path:
        return self._store.db_path

    @property
    def manifest(self) -> SupervisoryManifest:
        return self._manifest

    def close(self) -> None:
        if self._owns_transport:
            self._transport.close()

    def sync(
        self,
        exercises: Sequence[str] | None = None,
        *,
        verify_sha256: bool = True,
        include_granular: bool = False,
        granular_kinds: Sequence[str] | None = None,
    ) -> list[SyncResult]:
        """Download, verify, and atomically stage-sync pinned Tier 1 (and optional Tier 2) releases."""
        target_keys = select_exercises_to_sync(list(self._manifest.exercises.keys()), exercises)
        allowed_tier2 = _resolve_granular_kinds(granular_kinds)
        results: list[SyncResult] = []
        now_iso = self._clock().isoformat()

        def _is_file_synced(fspec: ReleaseFileSpec, existing: dict[str, str]) -> bool:
            if fspec.sha256:
                return existing.get(fspec.kind) == fspec.sha256
            return bool(existing.get(fspec.kind))

        plan: list[tuple[str, bool, list[ReleaseFileSpec], list[ReleaseFileSpec]]] = []
        for ex_key in target_keys:
            spec = self._manifest.exercises[ex_key]
            existing = self._store.synced_digests(ex_key)
            tier1_files = [f for f in spec.files if f.tier == 1]
            tier2_files = (
                [
                    f
                    for f in spec.files
                    if f.tier == 2 and (allowed_tier2 is None or f.kind in allowed_tier2)
                ]
                if include_granular
                else []
            )
            need_tier1 = not (
                verify_sha256 and all(_is_file_synced(f, existing) for f in tier1_files)
            )
            tier2_to_fetch = [
                f for f in tier2_files if not (verify_sha256 and _is_file_synced(f, existing))
            ]
            if not need_tier1 and not tier2_to_fetch:
                results.append(
                    SyncResult(
                        exercise=ex_key,
                        dataset=spec.dataset,
                        files_synced=0,
                        rows_loaded=0,
                        skipped_unchanged=True,
                        synced_at=now_iso,
                    )
                )
            else:
                plan.append((ex_key, need_tier1, tier1_files, tier2_to_fetch))

        for ex_key, need_tier1, tier1_files, tier2_to_fetch in plan:
            spec = self._manifest.exercises[ex_key]
            file_count = 0
            rows_loaded = 0

            # Download and SHA-256-verify outside any SQLite write lock so concurrent
            # writers are not blocked by network I/O and failures do not roll back prior
            # exercises. Unique temp filenames prevent concurrent syncs from clobbering
            # each other's .part files.
            tier1_payloads: dict[str, tuple[bytes, str]] = {}
            tier2_staged: list[tuple[ReleaseFileSpec, Path, str]] = []
            try:
                if need_tier1:
                    for fspec in tier1_files:
                        resp = self._transport.get(
                            fspec.url,
                            provider="supervisory",
                            allowed_hosts=self._manifest.allowed_hosts,
                            max_bytes=fspec.max_bytes,
                        )
                        if resp.status_code != 200:
                            raise CentralBankError(
                                ErrorCode.PROVIDER_UNAVAILABLE,
                                f"Supervisory release fetch failed with HTTP {resp.status_code} "
                                f"for {fspec.url}",
                            )
                        digest = hashlib.sha256(resp.body).hexdigest()
                        if verify_sha256 and fspec.sha256 and digest != fspec.sha256:
                            raise CentralBankError(
                                ErrorCode.INTERNAL_ERROR,
                                f"SHA-256 mismatch for {fspec.url}: expected {fspec.sha256}, "
                                f"got {digest}",
                            )
                        tier1_payloads[fspec.kind] = (resp.body, digest)

                if tier2_to_fetch:
                    self._store.downloads_dir.mkdir(parents=True, exist_ok=True)
                    for fspec in tier2_to_fetch:
                        with tempfile.NamedTemporaryFile(
                            dir=self._store.downloads_dir,
                            prefix=f"{ex_key}_{fspec.kind}_",
                            suffix=".csv.part",
                            delete=False,
                        ) as tmp_fp:
                            dest_path = Path(tmp_fp.name)
                        try:
                            dl = self._transport.stream_to_file(
                                fspec.url,
                                dest_path,
                                provider="supervisory",
                                allowed_hosts=self._manifest.allowed_hosts,
                                max_bytes=fspec.max_bytes,
                            )
                            if dl.status_code != 200:
                                raise CentralBankError(
                                    ErrorCode.PROVIDER_UNAVAILABLE,
                                    f"Supervisory release fetch failed with HTTP {dl.status_code} "
                                    f"for {fspec.url}",
                                )
                            if verify_sha256 and fspec.sha256 and dl.sha256 != fspec.sha256:
                                raise CentralBankError(
                                    ErrorCode.INTERNAL_ERROR,
                                    f"SHA-256 mismatch for {fspec.url}: expected {fspec.sha256}, "
                                    f"got {dl.sha256}",
                                )
                            tier2_staged.append((fspec, dest_path, dl.sha256))
                        except BaseException:
                            dest_path.unlink(missing_ok=True)
                            raise

                with self._store.atomic_staging() as stg_conn:
                    if tier1_payloads:
                        rows_loaded += ingest_exercise_payloads(
                            stg_conn,
                            spec,
                            tier1_payloads,
                            unit_map=self._units,
                            synced_at=now_iso,
                        )
                        file_count += len(tier1_payloads)
                        tier1_payloads.clear()
                    for fspec, dest_path, digest in tier2_staged:
                        rows_loaded += ingest_tier2_file(
                            stg_conn,
                            spec,
                            fspec,
                            dest_path,
                            digest=digest,
                            synced_at=now_iso,
                        )
                        file_count += 1
            finally:
                for _, dest_path, _ in tier2_staged:
                    dest_path.unlink(missing_ok=True)

            results.append(
                SyncResult(
                    exercise=ex_key,
                    dataset=spec.dataset,
                    files_synced=file_count,
                    rows_loaded=rows_loaded,
                    skipped_unchanged=False,
                    synced_at=now_iso,
                )
            )
        return results

    def status(self) -> SupervisoryStatus:
        """Return manifest exercises vs locally synced exercises and row counts."""
        return self._store.status(self._manifest)

    def search_banks(
        self,
        query: str,
        *,
        country: str | None = None,
        include_aggregates: bool = False,
        limit: int = 20,
    ) -> list[BankHit]:
        """Search banks by name, canonical LEI, historical LEI, or pseudo-LEI."""
        return self._store.search_banks(
            query,
            country=country,
            include_aggregates=include_aggregates,
            limit=limit,
        )

    def list_metrics(
        self,
        dataset: MetricDataset,
        *,
        exercise: str | None = None,
        query: str | None = None,
        template: str | None = None,
        limit: int = 25,
    ) -> list[MetricInfo]:
        """List or search supervisory metrics for transparency or eba_stress_test."""
        return self._store.list_metrics(
            dataset,
            exercise=exercise,
            query=query,
            template=template,
            limit=limit,
        )

    def get_facts(
        self,
        dataset: SupervisoryDataset,
        *,
        banks: Sequence[str] | None = None,
        country: str | None = None,
        metrics: Sequence[str] | None = None,
        exercise: str | None = None,
        periods: Sequence[int] | None = None,
        scenario: str | None = None,
        breakdown: BreakdownPreset | None = None,
        counterparty_country: str | None = None,
        include_breakdowns: bool = False,
        sort_by: SortBy = "default",
        limit: int = 200,
    ) -> BankFactsResult:
        """Query bank-level supervisory facts (defaulting to non-overlapping slices)."""
        return self._store.get_facts(
            dataset,
            self._manifest,
            banks=banks,
            country=country,
            metrics=metrics,
            exercise=exercise,
            periods=periods,
            scenario=scenario,
            breakdown=breakdown,
            counterparty_country=counterparty_country,
            include_breakdowns=include_breakdowns,
            sort_by=sort_by,
            limit=limit,
        )
