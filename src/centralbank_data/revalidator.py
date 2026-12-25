"""HTTP-server-only background conditional revalidator with decoupled cadence.

Never spawned by the Python SDK or CLI. Uses its own Transport instance so
background failures never trip the foreground circuit breaker or contend on
foreground pacing slots, and exits promptly on stop().
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from centralbank_data.cache import ttl_for_frequency
from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.indicators import CANONICAL_INDICATORS
from centralbank_data.providers.registry import load_provider_configs
from centralbank_data.service import CentralBankService
from centralbank_data.transport import Transport

# Providers verified to honor conditional HTTP 304 (If-Modified-Since / If-None-Match)
CONDITIONAL_304_PROVIDERS: frozenset[str] = frozenset(
    k for k, cfg in load_provider_configs().items() if cfg.supports_conditional_304
)
DEFAULT_304_INTERVAL_SECONDS = 20 * 60.0  # 20 min fast 304 check
DEFAULT_NON_304_TTL_FRACTION = 0.8
DEFAULT_POLL_TICK_SECONDS = 30.0
# Monthly and quarterly series change on a few known days; checking each one every 20 minutes
# would only load the publisher. The same goes for extended countries nobody sees by default.
SLOW_SERIES_INTERVAL_SECONDS = 5 * 3600.0
RETRY_INTERVAL_SECONDS = 10 * 60.0
RATE_LIMITED_RETRY_SECONDS = 3600.0
# These answer one request for many countries. The OECD allows about 60 downloads an hour, which
# asking for each country separately would use up by itself.
BATCHED_PROVIDERS: frozenset[str] = frozenset(
    k for k, cfg in load_provider_configs().items() if cfg.batch_revalidation
)
CATALOG_CHECK_INTERVAL_SECONDS = 3600.0
# All series of a batch are held in memory at once, and annual IMF figures alone are 280 series.
MAX_BATCH = 50
_PATIENCE = 2.5
_FAST_FREQUENCIES = frozenset({"D", "B", "W"})
_EXTENDED_SERIES = frozenset(
    m.series_id for d in CANONICAL_INDICATORS.values() for m in d.members if not m.default_member
)


def default_canonical_series() -> list[tuple[str, str, str]]:
    """Return `(series_id, provider, frequency)` for every indicator member.

    Extended countries are included: a member nobody keeps warm has no cached copy to fall back
    on when its provider is slow. Default members come first.
    """
    seen: set[str] = set()
    out: list[tuple[str, str, str]] = []
    for want_default in (True, False):
        for ind in CANONICAL_INDICATORS.values():
            for m in ind.members:
                if m.default_member is want_default and m.series_id not in seen:
                    seen.add(m.series_id)
                    out.append((m.series_id, m.provider, m.frequency))
    return out


class BackgroundRevalidator:
    """Single serial daemon thread revalidating canonical indicator series into SQLite."""

    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        series_targets: Sequence[tuple[str, str, str]] | None = None,
        conditional_interval_seconds: float = DEFAULT_304_INTERVAL_SECONDS,
        non_304_ttl_fraction: float = DEFAULT_NON_304_TTL_FRACTION,
        poll_tick_seconds: float = DEFAULT_POLL_TICK_SECONDS,
    ) -> None:
        self._cache_dir = cache_dir
        self._targets = (
            list(series_targets) if series_targets is not None else default_canonical_series()
        )
        self._cond_interval = max(1.0, conditional_interval_seconds)
        self._non_304_fraction = max(0.1, min(0.95, non_304_ttl_fraction))
        self._poll_tick = max(0.05, poll_tick_seconds)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._next_due: dict[str, float] = {}
        self._next_catalog_check = 0.0

    def interval_for(self, provider: str, frequency: str) -> float:
        if frequency.upper() not in _FAST_FREQUENCIES:
            return max(SLOW_SERIES_INTERVAL_SECONDS, self._cond_interval)
        if provider in CONDITIONAL_304_PROVIDERS:
            return self._cond_interval
        return ttl_for_frequency(frequency) * self._non_304_fraction

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="cbdata-revalidator",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def _run(self) -> None:
        # Dedicated service + Transport so background errors never trip foreground breakers.
        # Nobody waits on these requests, so slow publishers get longer to answer.
        transport = Transport(patience=_PATIENCE)
        svc = CentralBankService(cache_dir=self._cache_dir, transport=transport)
        try:
            # Short initial grace period so startup health checks stay completely uncontended
            if self._stop.wait(timeout=min(5.0, self._poll_tick)):
                return
            while not self._stop.is_set():
                for batch in self._due_batches():
                    if self._stop.is_set():
                        break
                    self._check_batch(svc, batch)
                if not self._stop.is_set() and time.monotonic() >= self._next_catalog_check:
                    self._refresh_catalogs(svc)
                    self._next_catalog_check = time.monotonic() + CATALOG_CHECK_INTERVAL_SECONDS
                self._stop.wait(timeout=self._poll_tick)
        finally:
            svc.close()
            transport.close()

    def _due_batches(self) -> list[list[tuple[str, str, str]]]:
        """Group what is due: slow series of one dataset together, everything else alone."""
        now = time.monotonic()
        batches: dict[str, list[tuple[str, str, str]]] = {}
        for target in self._targets:
            sid, provider, freq = target
            if now < self._next_due.get(sid, 0.0):
                continue
            together = provider in BATCHED_PROVIDERS and freq.upper() not in _FAST_FREQUENCIES
            batches.setdefault(":".join(sid.split(":")[:2]) if together else sid, []).append(target)
        return [b[i : i + MAX_BATCH] for b in batches.values() for i in range(0, len(b), MAX_BATCH)]

    def _check_batch(self, svc: CentralBankService, batch: list[tuple[str, str, str]]) -> None:
        outcomes = (
            {batch[0][0]: self._check_series(svc, batch[0][0])}
            if len(batch) == 1
            else self._check_together(svc, [sid for sid, _, _ in batch])
        )
        for sid, provider, freq in batch:
            interval = self.interval_for(provider, freq)
            if sid in _EXTENDED_SERIES:
                interval = max(interval, SLOW_SERIES_INTERVAL_SECONDS)
            error = outcomes.get(sid)
            if error == ErrorCode.RATE_LIMITED.value:
                interval = min(interval, RATE_LIMITED_RETRY_SECONDS)
            elif error is not None:
                interval = min(interval, RETRY_INTERVAL_SECONDS)
            self._next_due[sid] = time.monotonic() + interval

    def _check_together(self, svc: CentralBankService, sids: list[str]) -> dict[str, str | None]:
        """Refresh series sharing upstream requests; return the error of each, or None."""
        t0 = time.monotonic()
        errors: dict[str, str | None]
        try:
            results = svc.get_many(sids, last_n=1, refresh=True)
            errors = {
                sid: r.code.value if isinstance(r, CentralBankError) else None
                for sid, r in results.items()
            }
        except Exception as exc:  # noqa: BLE001 - see _check_series
            errors = dict.fromkeys(sids, type(exc).__name__)
        counts = Counter(error or "200" for error in errors.values())
        name = ":".join(sids[0].split(":")[:2])
        _log({"revalidator": name, "outcomes": dict(counts), "duration_ms": _elapsed_ms(t0)})
        return errors

    def _check_series(self, svc: CentralBankService, sid: str) -> str | None:
        """Refresh one series; return the error, or None."""
        t0 = time.monotonic()
        error: str | None = None
        try:
            outcome = svc.revalidate_series(sid)
        except CentralBankError as exc:
            outcome = error = exc.code.value
        except Exception as exc:  # noqa: BLE001 - one bad series must not end the refresher
            outcome = error = type(exc).__name__
        _log({"revalidator": sid, "outcome": outcome, "duration_ms": _elapsed_ms(t0)})
        return error

    def _refresh_catalogs(self, svc: CentralBankService) -> None:
        t0 = time.monotonic()
        try:
            outcomes = svc.refresh_expired_catalogs()
        except Exception as exc:  # noqa: BLE001 - see _check_series
            outcomes = {"error": type(exc).__name__}
        if outcomes:
            _log({"catalog_refresh": outcomes, "duration_ms": _elapsed_ms(t0)})


def _elapsed_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 2)


def _log(record: dict[str, object]) -> None:
    sys.stderr.write(json.dumps(record, separators=(",", ":")) + "\n")
