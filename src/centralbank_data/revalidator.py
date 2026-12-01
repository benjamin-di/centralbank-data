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
from collections.abc import Sequence
from pathlib import Path

from centralbank_data.cache import ttl_for_frequency
from centralbank_data.errors import CentralBankError
from centralbank_data.indicators import CANONICAL_INDICATORS
from centralbank_data.service import CentralBankService

# Providers verified to honor conditional HTTP 304 (If-Modified-Since / If-None-Match)
CONDITIONAL_304_PROVIDERS: frozenset[str] = frozenset({"ecb", "bis", "snb", "bde"})
DEFAULT_304_INTERVAL_SECONDS = 20 * 60.0  # 20 min fast 304 check
DEFAULT_NON_304_TTL_FRACTION = 0.8
DEFAULT_POLL_TICK_SECONDS = 30.0


def default_canonical_series() -> list[tuple[str, str, str]]:
    """Return `(series_id, provider, frequency)` for default canonical indicator members."""
    seen: set[str] = set()
    out: list[tuple[str, str, str]] = []
    for ind in CANONICAL_INDICATORS.values():
        for m in ind.members:
            if m.default_member and m.series_id not in seen:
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
        self._last_checked: dict[str, float] = {}

    def interval_for(self, provider: str, frequency: str) -> float:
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
        # Dedicated service + Transport so background errors never trip foreground breakers
        svc = CentralBankService(cache_dir=self._cache_dir)
        try:
            # Short initial grace period so startup health checks stay completely uncontended
            if self._stop.wait(timeout=min(5.0, self._poll_tick)):
                return
            while not self._stop.is_set():
                now = time.monotonic()
                for sid, provider, freq in self._targets:
                    if self._stop.is_set():
                        break
                    due_after = self.interval_for(provider, freq)
                    last = self._last_checked.get(sid)
                    if last is not None and (now - last) < due_after:
                        continue
                    self._last_checked[sid] = now
                    t0 = time.monotonic()
                    try:
                        outcome = svc.revalidate_series(sid)
                        elapsed = round((time.monotonic() - t0) * 1000.0, 2)
                        sys.stderr.write(
                            json.dumps(
                                {
                                    "revalidator": sid,
                                    "outcome": outcome,
                                    "duration_ms": elapsed,
                                },
                                separators=(",", ":"),
                            )
                            + "\n"
                        )
                    except CentralBankError as exc:
                        elapsed = round((time.monotonic() - t0) * 1000.0, 2)
                        sys.stderr.write(
                            json.dumps(
                                {
                                    "revalidator": sid,
                                    "outcome": exc.code.value,
                                    "duration_ms": elapsed,
                                },
                                separators=(",", ":"),
                            )
                            + "\n"
                        )
                    except (OSError, ValueError) as exc:
                        elapsed = round((time.monotonic() - t0) * 1000.0, 2)
                        sys.stderr.write(
                            json.dumps(
                                {
                                    "revalidator": sid,
                                    "outcome": type(exc).__name__,
                                    "duration_ms": elapsed,
                                },
                                separators=(",", ":"),
                            )
                            + "\n"
                        )
                self._stop.wait(timeout=self._poll_tick)
        finally:
            svc.close()
