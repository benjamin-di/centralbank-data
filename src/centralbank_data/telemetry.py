"""Thread-safe per-call telemetry collector using stdlib contextvars."""

from __future__ import annotations

import contextvars
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, TypeVar

T = TypeVar("T")
R = TypeVar("R")

_current_metrics: contextvars.ContextVar[CallMetrics | None] = contextvars.ContextVar(
    "cbdata_call_metrics",
    default=None,
)
_current_caller: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "cbdata_caller_hash",
    default=None,
)


@dataclass
class CallMetrics:
    """Thread-safe counters accumulated across a single SDK/MCP call (including worker threads)."""

    cache_hits: int = 0
    cache_misses: int = 0
    stale_served: int = 0
    upstream_calls: int = 0
    upstream_ms: float = 0.0
    pace_wait_ms: float = 0.0
    upstream_bytes: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def record_cache_hit(self) -> None:
        with self._lock:
            self.cache_hits += 1

    def record_cache_miss(self) -> None:
        with self._lock:
            self.cache_misses += 1

    def record_stale_served(self) -> None:
        with self._lock:
            self.stale_served += 1

    def record_pace_wait(self, wait_ms: float) -> None:
        if wait_ms <= 0:
            return
        with self._lock:
            self.pace_wait_ms += wait_ms

    def record_upstream(self, elapsed_ms: float, response_bytes: int = 0) -> None:
        with self._lock:
            self.upstream_calls += 1
            self.upstream_ms += max(0.0, elapsed_ms)
            self.upstream_bytes += max(0, response_bytes)

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "cache_hits": self.cache_hits,
                "cache_misses": self.cache_misses,
                "stale_served": self.stale_served,
                "upstream_calls": self.upstream_calls,
                "upstream_ms": round(self.upstream_ms, 2),
                "pace_wait_ms": round(self.pace_wait_ms, 2),
                "upstream_bytes": self.upstream_bytes,
            }


def current_metrics() -> CallMetrics | None:
    return _current_metrics.get()


def start_call_metrics() -> tuple[CallMetrics, contextvars.Token[CallMetrics | None]]:
    metrics = CallMetrics()
    token = _current_metrics.set(metrics)
    return metrics, token


def reset_call_metrics(token: contextvars.Token[CallMetrics | None]) -> None:
    _current_metrics.reset(token)


def current_caller_hash() -> str | None:
    return _current_caller.get()


def set_caller_hash(caller_hash: str | None) -> contextvars.Token[str | None]:
    return _current_caller.set(caller_hash)


def reset_caller_hash(token: contextvars.Token[str | None]) -> None:
    _current_caller.reset(token)


def map_with_context(
    pool: ThreadPoolExecutor,
    fn: Callable[[T], R],
    items: Iterable[T],
) -> list[R]:
    """Run fn over items in pool while propagating current contextvars to every worker task."""
    futures = [pool.submit(contextvars.copy_context().run, fn, item) for item in items]
    return [f.result() for f in futures]
