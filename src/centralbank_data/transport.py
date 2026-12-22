"""Single network boundary: host allowlist, redirect guard, byte cap, pacing, breaker."""

from __future__ import annotations

import contextvars
import hashlib
import random
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from centralbank_data.errors import CentralBankError, ErrorCode
from centralbank_data.telemetry import current_metrics
from centralbank_data.version import __version__

MAX_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB decoded streaming cap
MAX_REDIRECT_HOPS = 5
DEFAULT_USER_AGENT = (
    f"centralbank-data/{__version__} (+https://github.com/benjamin-di/centralbank-data)"
)
# Gateway hiccups worth one immediate retry; a plain 500 or a read timeout is not.
_RETRYABLE_STATUS = frozenset({502, 503, 504})
_MAX_ATTEMPTS = 2

_quick_fail_timeout: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "cbdata_quick_fail_timeout", default=None
)


@contextmanager
def quick_fail(timeout_seconds: float) -> Iterator[None]:
    """Cap the timeout and skip retries while the caller holds an acceptable cached copy."""
    token = _quick_fail_timeout.set(timeout_seconds)
    try:
        yield
    finally:
        _quick_fail_timeout.reset(token)


class _TransientError(CentralBankError):
    """Failure that may succeed on an immediate retry; not yet counted by the breaker."""


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """Normalized HTTP response returned by Transport.get()."""

    status_code: int
    url: str
    headers: dict[str, str]
    body: bytes

    def text(self, encoding: str = "utf-8") -> str:
        decoded = self.body.decode(encoding, errors="replace")
        return decoded.lstrip("\ufeff")


@dataclass(frozen=True, slots=True)
class StreamDownloadResult:
    """Normalized streaming download result returned by Transport.stream_to_file()."""

    status_code: int
    url: str
    headers: dict[str, str]
    bytes_written: int
    sha256: str


@dataclass
class _BreakerState:
    consecutive_failures: int = 0
    open_until: float = 0.0


class Transport:
    """Single network module enforcing allowlists, redirect checks, pacing, cap, and breaker."""

    _patience: float = 1.0

    def __init__(
        self,
        *,
        timeout_seconds: float = 20.0,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        min_interval_seconds: float = 0.25,
        breaker_threshold: int = 3,
        breaker_cooldown_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
        sleeper: Callable[[float], None] | None = None,
        client: httpx.Client | None = None,
        patience: float = 1.0,
    ) -> None:
        """Create the client; `patience` stretches every timeout for work nobody waits on."""
        self._timeout = timeout_seconds
        self._patience = patience
        self._max_response_bytes = max_response_bytes
        self._min_interval = min_interval_seconds
        self._breaker_threshold = breaker_threshold
        self._breaker_cooldown = breaker_cooldown_seconds
        self._clock = clock or time.monotonic
        self._sleep = sleeper or time.sleep
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=False,
            headers={"User-Agent": DEFAULT_USER_AGENT},
        )
        self._lock = threading.Lock()
        self._last_request_at: dict[str, float] = {}
        self._host_intervals: dict[str, float] = {}
        self._breakers: dict[str, _BreakerState] = {}
        self._provider_timeouts: dict[str, float] = {}

    @property
    def is_patient(self) -> bool:
        """Whether this client serves background work that can wait for slow, complete answers."""
        return self._patience > 1.0

    def set_provider_timeout(self, provider: str, timeout_seconds: float) -> None:
        """Override the request timeout for a provider whose API is known to respond slowly."""
        if not hasattr(self, "_provider_timeouts"):
            return
        self._provider_timeouts[provider] = max(1.0, timeout_seconds)

    def _timeout_for(self, provider: str) -> float:
        timeout = self._provider_timeouts.get(provider, self._timeout) * self._patience
        cap = _quick_fail_timeout.get()
        return timeout if cap is None else min(timeout, cap)

    def _gave_up_early(self, provider: str, exc: Exception) -> bool:
        """Whether we stopped waiting before the provider's own timeout.

        Giving up early is no evidence of an outage, so the breaker must not count it.
        """
        cap = _quick_fail_timeout.get()
        full = self._provider_timeouts.get(provider, self._timeout) * self._patience
        return isinstance(exc, httpx.TimeoutException) and cap is not None and cap < full

    def _with_retry(self, provider: str, send: Callable[[], HttpResponse]) -> HttpResponse:
        """Run one request, retrying a transient failure once before the breaker counts it."""
        attempts = 1 if _quick_fail_timeout.get() is not None else _MAX_ATTEMPTS
        for attempt in range(1, attempts + 1):
            try:
                return send()
            except _TransientError as exc:
                if attempt < attempts:
                    self._sleep(random.uniform(0.3, 0.9))
                    continue
                self._record_failure(provider)
                raise CentralBankError(exc.code, exc.message, retryable=True) from exc
        raise AssertionError("unreachable")  # pragma: no cover

    def set_host_interval(self, host: str, min_interval_seconds: float) -> None:
        """Configure a per-host minimum pacing interval override."""
        if not hasattr(self, "_lock"):
            return
        with self._lock:
            self._host_intervals[host.lower()] = max(0.0, min_interval_seconds)

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def breaker_status(self, provider: str) -> tuple[bool, int | None]:
        """Return `(is_open, retry_after_seconds)` for a provider's in-memory breaker."""
        with self._lock:
            state = self._breakers.get(provider)
            if state is None:
                return False, None
            now = self._clock()
            if state.open_until > now:
                return True, max(1, int(state.open_until - now))
            return False, None

    def _validate_url(self, url: str, allowed_hosts: frozenset[str]) -> str:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Refusing non-HTTPS URL: {url!r}",
            )
        host = (parsed.hostname or "").lower()
        if not host or host not in allowed_hosts:
            raise CentralBankError(
                ErrorCode.INVALID_ARGUMENT,
                f"Host {host!r} is not in provider allowlist.",
            )
        return host

    def _pace(self, host: str) -> None:
        with self._lock:
            interval = self._host_intervals.get(host.lower(), self._min_interval)
            if interval <= 0:
                return
            now = self._clock()
            last = self._last_request_at.get(host)
            if last is None:
                self._last_request_at[host] = now
                return
            next_slot = max(now, last + interval)
            self._last_request_at[host] = next_slot
            remaining = next_slot - now
        if remaining > 0:
            metrics = current_metrics()
            if metrics is not None:
                metrics.record_pace_wait(remaining * 1000.0)
            self._sleep(remaining)

    def _record_success(self, provider: str) -> None:
        with self._lock:
            self._breakers.pop(provider, None)

    def _record_failure(self, provider: str, retry_after: int | None = None) -> int:
        with self._lock:
            state = self._breakers.setdefault(provider, _BreakerState())
            state.consecutive_failures += 1
            now = self._clock()
            cooldown = float(retry_after) if retry_after is not None else self._breaker_cooldown
            if retry_after is not None or state.consecutive_failures >= self._breaker_threshold:
                state.open_until = now + min(cooldown, 600.0)
            return max(1, int(cooldown))

    def get(
        self,
        url: str,
        *,
        provider: str,
        allowed_hosts: frozenset[str],
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        max_bytes: int | None = None,
        allow_redirects: bool = True,
    ) -> HttpResponse:
        """Perform an allowlisted, paced, byte-capped HTTPS GET with per-hop redirect checks."""
        return self._with_retry(
            provider,
            lambda: self._get_once(
                url,
                provider=provider,
                allowed_hosts=allowed_hosts,
                headers=headers,
                params=params,
                max_bytes=max_bytes,
                allow_redirects=allow_redirects,
            ),
        )

    def _get_once(
        self,
        url: str,
        *,
        provider: str,
        allowed_hosts: frozenset[str],
        headers: dict[str, str] | None,
        params: dict[str, str] | None,
        max_bytes: int | None,
        allow_redirects: bool,
    ) -> HttpResponse:
        is_open, retry_after = self.breaker_status(provider)
        if is_open:
            raise CentralBankError(
                ErrorCode.RATE_LIMITED,
                f"Provider {provider!r} circuit breaker is open.",
                retryable=True,
                retry_after_seconds=retry_after,
            )

        cap = max_bytes if max_bytes is not None else self._max_response_bytes
        current_url = url
        current_params = params
        req_headers = {"User-Agent": DEFAULT_USER_AGENT, **(headers or {})}

        for _hop in range(MAX_REDIRECT_HOPS + 1):
            host = self._validate_url(current_url, allowed_hosts)
            self._pace(host)

            req_t0 = self._clock()
            bytes_read = 0
            try:
                with self._client.stream(
                    "GET",
                    current_url,
                    headers=req_headers,
                    params=current_params,
                    timeout=self._timeout_for(provider),
                ) as resp:
                    status = resp.status_code
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}

                    if status in (301, 302, 303, 307, 308):
                        if not allow_redirects:
                            self._record_success(provider)
                            return HttpResponse(
                                status_code=status,
                                url=str(resp.url),
                                headers=resp_headers,
                                body=b"",
                            )
                        location = resp_headers.get("location")
                        if not location:
                            raise CentralBankError(
                                ErrorCode.PROVIDER_UNAVAILABLE,
                                f"Provider {provider!r} returned redirect without Location.",
                            )
                        current_url = urljoin(current_url, location)
                        current_params = None
                        self._validate_url(current_url, allowed_hosts)
                        continue

                    if status == 429:
                        ra_raw = resp_headers.get("retry-after", "")
                        ra_val = int(ra_raw) if ra_raw.isdigit() else 60
                        cooldown = self._record_failure(provider, retry_after=ra_val)
                        raise CentralBankError(
                            ErrorCode.RATE_LIMITED,
                            f"Provider {provider!r} returned HTTP 429.",
                            retryable=True,
                            retry_after_seconds=cooldown,
                        )

                    if status in _RETRYABLE_STATUS:
                        raise _TransientError(
                            ErrorCode.PROVIDER_UNAVAILABLE,
                            f"Provider {provider!r} returned HTTP {status}.",
                        )
                    if status >= 500:
                        self._record_failure(provider)
                        raise CentralBankError(
                            ErrorCode.PROVIDER_UNAVAILABLE,
                            f"Provider {provider!r} returned HTTP {status}.",
                            retryable=True,
                        )

                    chunks: list[bytes] = []
                    total = 0
                    for chunk in resp.iter_bytes():
                        total += len(chunk)
                        bytes_read = total
                        if total > cap:
                            raise CentralBankError(
                                ErrorCode.RESPONSE_TOO_LARGE,
                                f"Response from {provider!r} exceeded {cap} decoded bytes.",
                                retryable=False,
                            )
                        chunks.append(chunk)

                    self._record_success(provider)
                    return HttpResponse(
                        status_code=status,
                        url=str(resp.url),
                        headers=resp_headers,
                        body=b"".join(chunks),
                    )
            except CentralBankError:
                raise
            except httpx.NetworkError as exc:
                raise _TransientError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"Network error contacting provider {provider!r}: {type(exc).__name__}",
                ) from exc
            except httpx.HTTPError as exc:
                if not self._gave_up_early(provider, exc):
                    self._record_failure(provider)
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"Network error contacting provider {provider!r}: {type(exc).__name__}",
                    retryable=True,
                ) from exc
            finally:
                metrics = current_metrics()
                if metrics is not None:
                    metrics.record_upstream(
                        (self._clock() - req_t0) * 1000.0,
                        bytes_read,
                    )

        raise CentralBankError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"Provider {provider!r} exceeded maximum redirect hops ({MAX_REDIRECT_HOPS}).",
            retryable=False,
        )

    def stream_to_file(
        self,
        url: str,
        dest_path: Path,
        *,
        provider: str,
        allowed_hosts: frozenset[str],
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
        allow_redirects: bool = True,
    ) -> StreamDownloadResult:
        """Stream an allowlisted, paced, byte-capped HTTPS GET directly to disk with SHA-256."""
        is_open, retry_after = self.breaker_status(provider)
        if is_open:
            raise CentralBankError(
                ErrorCode.RATE_LIMITED,
                f"Provider {provider!r} circuit breaker is open.",
                retryable=True,
                retry_after_seconds=retry_after,
            )

        cap = max_bytes if max_bytes is not None else self._max_response_bytes
        current_url = url
        req_headers = {"User-Agent": DEFAULT_USER_AGENT, **(headers or {})}

        for _hop in range(MAX_REDIRECT_HOPS + 1):
            host = self._validate_url(current_url, allowed_hosts)
            self._pace(host)

            req_t0 = self._clock()
            bytes_read = 0
            try:
                with self._client.stream(
                    "GET",
                    current_url,
                    headers=req_headers,
                    timeout=self._timeout,
                ) as resp:
                    status = resp.status_code
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}

                    if status in (301, 302, 303, 307, 308):
                        if not allow_redirects:
                            self._record_success(provider)
                            return StreamDownloadResult(
                                status_code=status,
                                url=str(resp.url),
                                headers=resp_headers,
                                bytes_written=0,
                                sha256=hashlib.sha256(b"").hexdigest(),
                            )
                        location = resp_headers.get("location")
                        if not location:
                            raise CentralBankError(
                                ErrorCode.PROVIDER_UNAVAILABLE,
                                f"Provider {provider!r} returned redirect without Location.",
                            )
                        current_url = urljoin(current_url, location)
                        self._validate_url(current_url, allowed_hosts)
                        continue

                    if status == 429:
                        ra_raw = resp_headers.get("retry-after", "")
                        ra_val = int(ra_raw) if ra_raw.isdigit() else 60
                        cooldown = self._record_failure(provider, retry_after=ra_val)
                        raise CentralBankError(
                            ErrorCode.RATE_LIMITED,
                            f"Provider {provider!r} returned HTTP 429.",
                            retryable=True,
                            retry_after_seconds=cooldown,
                        )

                    if status >= 500:
                        self._record_failure(provider)
                        raise CentralBankError(
                            ErrorCode.PROVIDER_UNAVAILABLE,
                            f"Provider {provider!r} returned HTTP {status}.",
                            retryable=True,
                        )

                    dest_path.parent.mkdir(parents=True, exist_ok=True)
                    hasher = hashlib.sha256()
                    total = 0
                    failed = False
                    try:
                        with dest_path.open("wb") as fp:
                            for chunk in resp.iter_bytes():
                                total += len(chunk)
                                bytes_read = total
                                if total > cap:
                                    raise CentralBankError(
                                        ErrorCode.RESPONSE_TOO_LARGE,
                                        f"Response from {provider!r} exceeded {cap} decoded bytes.",
                                        retryable=False,
                                    )
                                hasher.update(chunk)
                                fp.write(chunk)
                    except BaseException:
                        failed = True
                        raise
                    finally:
                        if failed:
                            dest_path.unlink(missing_ok=True)

                    self._record_success(provider)
                    return StreamDownloadResult(
                        status_code=status,
                        url=str(resp.url),
                        headers=resp_headers,
                        bytes_written=total,
                        sha256=hasher.hexdigest(),
                    )
            except CentralBankError:
                dest_path.unlink(missing_ok=True)
                raise
            except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPError) as exc:
                dest_path.unlink(missing_ok=True)
                self._record_failure(provider)
                raise CentralBankError(
                    ErrorCode.PROVIDER_UNAVAILABLE,
                    f"Network error contacting provider {provider!r}: {type(exc).__name__}",
                    retryable=True,
                ) from exc
            finally:
                metrics = current_metrics()
                if metrics is not None:
                    metrics.record_upstream(
                        (self._clock() - req_t0) * 1000.0,
                        bytes_read,
                    )

        raise CentralBankError(
            ErrorCode.PROVIDER_UNAVAILABLE,
            f"Provider {provider!r} exceeded maximum redirect hops ({MAX_REDIRECT_HOPS}).",
            retryable=False,
        )

    def post(
        self,
        url: str,
        *,
        provider: str,
        allowed_hosts: frozenset[str],
        json_body: dict[str, object],
        headers: dict[str, str] | None = None,
        max_bytes: int | None = None,
    ) -> HttpResponse:
        """Perform an allowlisted, paced, byte-capped HTTPS POST (e.g. StatBank /v1/data).

        Only used for read-only queries, so a transient failure is safe to repeat.
        """
        return self._with_retry(
            provider,
            lambda: self._post_once(
                url,
                provider=provider,
                allowed_hosts=allowed_hosts,
                json_body=json_body,
                headers=headers,
                max_bytes=max_bytes,
            ),
        )

    def _post_once(
        self,
        url: str,
        *,
        provider: str,
        allowed_hosts: frozenset[str],
        json_body: dict[str, object],
        headers: dict[str, str] | None,
        max_bytes: int | None,
    ) -> HttpResponse:
        is_open, retry_after = self.breaker_status(provider)
        if is_open:
            raise CentralBankError(
                ErrorCode.RATE_LIMITED,
                f"Provider {provider!r} circuit breaker is open.",
                retryable=True,
                retry_after_seconds=retry_after,
            )

        cap = max_bytes if max_bytes is not None else self._max_response_bytes
        host = self._validate_url(url, allowed_hosts)
        self._pace(host)
        req_headers = {"User-Agent": DEFAULT_USER_AGENT, **(headers or {})}

        req_t0 = self._clock()
        bytes_read = 0
        try:
            with self._client.stream(
                "POST",
                url,
                headers=req_headers,
                json=json_body,
                timeout=self._timeout_for(provider),
            ) as resp:
                status = resp.status_code
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                if status == 429:
                    ra_raw = resp_headers.get("retry-after", "")
                    ra_val = int(ra_raw) if ra_raw.isdigit() else 60
                    cooldown = self._record_failure(provider, retry_after=ra_val)
                    raise CentralBankError(
                        ErrorCode.RATE_LIMITED,
                        f"Provider {provider!r} returned HTTP 429.",
                        retryable=True,
                        retry_after_seconds=cooldown,
                    )
                if status in _RETRYABLE_STATUS:
                    raise _TransientError(
                        ErrorCode.PROVIDER_UNAVAILABLE,
                        f"Provider {provider!r} returned HTTP {status}.",
                    )
                if status >= 500:
                    self._record_failure(provider)
                    raise CentralBankError(
                        ErrorCode.PROVIDER_UNAVAILABLE,
                        f"Provider {provider!r} returned HTTP {status}.",
                        retryable=True,
                    )
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_bytes():
                    total += len(chunk)
                    bytes_read = total
                    if total > cap:
                        raise CentralBankError(
                            ErrorCode.RESPONSE_TOO_LARGE,
                            f"Response from {provider!r} exceeded {cap} decoded bytes.",
                            retryable=False,
                        )
                    chunks.append(chunk)
                self._record_success(provider)
                return HttpResponse(
                    status_code=status,
                    url=str(resp.url),
                    headers=resp_headers,
                    body=b"".join(chunks),
                )
        except CentralBankError:
            raise
        except httpx.NetworkError as exc:
            raise _TransientError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Network error contacting provider {provider!r}: {type(exc).__name__}",
            ) from exc
        except httpx.HTTPError as exc:
            if not self._gave_up_early(provider, exc):
                self._record_failure(provider)
            raise CentralBankError(
                ErrorCode.PROVIDER_UNAVAILABLE,
                f"Network error contacting provider {provider!r}: {type(exc).__name__}",
                retryable=True,
            ) from exc
        finally:
            metrics = current_metrics()
            if metrics is not None:
                metrics.record_upstream(
                    (self._clock() - req_t0) * 1000.0,
                    bytes_read,
                )
