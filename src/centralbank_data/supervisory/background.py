"""HTTP-server-only background supervisory auto-syncer with Tier 1 -> Tier 2 ordering.

Never spawned by the Python SDK or CLI. Uses its own SupervisoryService + Transport
so background EBA/ECB fetches never contend on or trip foreground circuit breakers,
and commits each exercise atomically via SQLite WAL snapshot isolation.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from centralbank_data.errors import CentralBankError
from centralbank_data.supervisory.service import SupervisoryService

DEFAULT_GRACE_SECONDS = 5.0
DEFAULT_RETRY_DELAYS: tuple[float, ...] = (300.0, 900.0, 3600.0)


def parse_auto_sync_env(
    env: dict[str, str] | None = None,
) -> tuple[list[str] | None, bool] | None:
    """Parse CBDATA_SUPERVISORY_AUTO_SYNC and CBDATA_SUPERVISORY_GRANULAR.

    Returns:
      - `None` when auto-sync is disabled/unset.
      - `(None, include_granular)` when set to `"all"`.
      - `([ex1, ex2, ...], include_granular)` when set to comma-separated exercises.
    """
    src = os.environ if env is None else env
    raw = src.get("CBDATA_SUPERVISORY_AUTO_SYNC", "").strip()
    if not raw or raw.lower() in {"0", "false", "no", "off", "none"}:
        return None
    granular = src.get("CBDATA_SUPERVISORY_GRANULAR", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if raw.lower() == "all":
        return None, granular
    exercises = [tok.strip().upper() for tok in raw.split(",") if tok.strip()]
    if not exercises:
        return None
    return exercises, granular


class BackgroundSupervisorySync:
    """Non-blocking background daemon that syncs pinned supervisory exercises on startup."""

    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        exercises: Sequence[str] | None = None,
        include_granular: bool = False,
        grace_seconds: float = DEFAULT_GRACE_SECONDS,
        retry_delays: Sequence[float] = DEFAULT_RETRY_DELAYS,
        verify_sha256: bool = True,
        service_factory: Callable[[], SupervisoryService] | None = None,
    ) -> None:
        self._cache_dir = cache_dir
        self._exercises = list(exercises) if exercises is not None else None
        self._include_granular = include_granular
        self._grace = max(0.0, grace_seconds)
        self._retry_delays = tuple(retry_delays)
        self._verify_sha256 = verify_sha256
        self._service_factory = service_factory
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._in_progress = False
        self._last_error: str | None = None

    @property
    def sync_in_progress(self) -> bool:
        with self._lock:
            return self._in_progress

    @property
    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="cbdata-supervisory-sync",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _log(self, event: str, **fields: object) -> None:
        record = {"component": "supervisory_auto_sync", "event": event, **fields}
        sys.stderr.write(json.dumps(record, separators=(",", ":")) + "\n")

    def _run(self) -> None:
        if self._grace > 0 and self._stop.wait(timeout=self._grace):
            return

        svc = (
            self._service_factory()
            if self._service_factory is not None
            else SupervisoryService(cache_dir=self._cache_dir)
        )
        try:
            with self._lock:
                self._in_progress = True
                self._last_error = None

            removed = svc._store.cleanup_stale_downloads()
            if removed:
                self._log("cleaned_stale_files", count=removed)

            target_list = (
                list(self._exercises)
                if self._exercises is not None
                else list(svc.manifest.exercises.keys())
            )
            # Phase 1: Tier 1 for all target exercises first (fast, headline bank queries ready)
            # Phase 2: Tier 2 granular one exercise at a time (if enabled)
            stages: list[tuple[str, bool]] = [("tier1", False)]
            if self._include_granular:
                stages.append(("tier2", True))

            for attempt in range(len(self._retry_delays) + 1):
                if self._stop.is_set():
                    return
                failed = False
                for stage_name, granular in stages:
                    for ex in target_list:
                        if self._stop.is_set():
                            return
                        t0 = time.monotonic()
                        try:
                            res = svc.sync(
                                [ex],
                                verify_sha256=self._verify_sha256,
                                include_granular=granular,
                            )
                            elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
                            rows = sum(r.rows_loaded for r in res)
                            skipped = all(r.skipped_unchanged for r in res)
                            if not skipped:
                                self._log(
                                    "synced",
                                    stage=stage_name,
                                    exercise=ex,
                                    rows=rows,
                                    duration_ms=elapsed_ms,
                                )
                        except (CentralBankError, OSError) as exc:
                            failed = True
                            with self._lock:
                                self._last_error = f"{ex} ({stage_name}): {exc}"
                            self._log(
                                "sync_error",
                                stage=stage_name,
                                exercise=ex,
                                attempt=attempt + 1,
                                error=str(exc),
                            )
                if not failed:
                    with self._lock:
                        self._last_error = None
                    return
                if attempt < len(self._retry_delays):
                    delay = self._retry_delays[attempt]
                    if self._stop.wait(timeout=delay):
                        return
        finally:
            with self._lock:
                self._in_progress = False
            svc.close()
