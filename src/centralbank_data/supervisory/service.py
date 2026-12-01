"""Synchronous SupervisoryService facade for Tier 1 bank-level supervisory data."""

from __future__ import annotations

import datetime
import hashlib
from collections.abc import Callable, Sequence
from pathlib import Path

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.supervisory.ingest import ingest_exercise_payloads, select_exercises_to_sync
from centralbank_data.supervisory.manifest import load_supervisory_manifest, load_supervisory_units
from centralbank_data.supervisory.models import (
    BankFactsResult,
    BankHit,
    MetricDataset,
    MetricInfo,
    SupervisoryDataset,
    SupervisoryManifest,
    SupervisoryStatus,
    SyncResult,
)
from centralbank_data.supervisory.store import SupervisoryStore
from centralbank_data.transport import Transport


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
    ) -> list[SyncResult]:
        """Download, verify, and atomically stage-sync pinned Tier 1 supervisory releases."""
        target_keys = select_exercises_to_sync(list(self._manifest.exercises.keys()), exercises)
        results: list[SyncResult] = []
        now_iso = self._clock().isoformat()

        exercises_to_fetch: list[str] = []
        for ex_key in target_keys:
            spec = self._manifest.exercises[ex_key]
            existing = self._store.synced_digests(ex_key)
            if verify_sha256 and all(existing.get(f.kind) == f.sha256 for f in spec.files):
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
                exercises_to_fetch.append(ex_key)

        if exercises_to_fetch:
            with self._store.atomic_staging() as stg_conn:
                for ex_key in exercises_to_fetch:
                    spec = self._manifest.exercises[ex_key]
                    payloads: dict[str, tuple[bytes, str]] = {}
                    for fspec in spec.files:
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
                        if verify_sha256 and digest != fspec.sha256:
                            raise CentralBankError(
                                ErrorCode.INTERNAL_ERROR,
                                f"SHA-256 mismatch for {fspec.url}: expected {fspec.sha256}, "
                                f"got {digest}",
                            )
                        payloads[fspec.kind] = (resp.body, digest)
                    rows_loaded = ingest_exercise_payloads(
                        stg_conn,
                        spec,
                        payloads,
                        unit_map=self._units,
                        synced_at=now_iso,
                    )
                    file_count = len(payloads)
                    payloads.clear()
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
        include_breakdowns: bool = False,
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
            include_breakdowns=include_breakdowns,
            limit=limit,
        )
