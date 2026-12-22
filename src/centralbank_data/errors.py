"""Closed error taxonomy and self-describing error envelopes."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """Closed error codes returned by SDK and MCP surfaces."""

    INVALID_ARGUMENT = "invalid_argument"
    NOT_FOUND = "not_found"
    RATE_LIMITED = "rate_limited"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    RESPONSE_TOO_LARGE = "response_too_large"
    INTERNAL_ERROR = "internal_error"


class PublicErrorAction(StrEnum):
    """Closed remediation actions for MCP error envelopes."""

    RETRY_LATER = "retry_later"
    REPAIR_LOCAL_INFRASTRUCTURE = "repair_local_infrastructure"
    NONE = "none"


ERROR_METADATA: dict[ErrorCode, tuple[PublicErrorAction, str]] = {
    ErrorCode.INVALID_ARGUMENT: (
        PublicErrorAction.NONE,
        (
            "Check the arguments and try again. Use exact '<provider>:<dataset>:<key>' "
            "IDs (for example 'ecb:EXR:D.USD.EUR.SP00.A') without wildcards, and ISO "
            "YYYY-MM-DD dates."
        ),
    ),
    ErrorCode.NOT_FOUND: (
        PublicErrorAction.NONE,
        (
            "Verify the provider, dataset, or series key with cb_search_series or "
            "cb_describe_dataset before retrying."
        ),
    ),
    ErrorCode.RATE_LIMITED: (
        PublicErrorAction.RETRY_LATER,
        "Wait for the cooldown window to elapse, then retry once.",
    ),
    ErrorCode.PROVIDER_UNAVAILABLE: (
        PublicErrorAction.RETRY_LATER,
        "The upstream central bank API is temporarily unavailable; retry shortly.",
    ),
    ErrorCode.RESPONSE_TOO_LARGE: (
        PublicErrorAction.NONE,
        "Narrow the request with a tighter start/end date window or smaller last_n.",
    ),
    ErrorCode.INTERNAL_ERROR: (
        PublicErrorAction.REPAIR_LOCAL_INFRASTRUCTURE,
        "An unexpected local error occurred; check local cache permissions and logs.",
    ),
}


# Messages for these codes are written by this package from the caller's own arguments, so they
# are safe and useful to return. Other codes may wrap upstream or local details.
_PUBLIC_MESSAGE_CODES = frozenset(
    {ErrorCode.INVALID_ARGUMENT, ErrorCode.NOT_FOUND, ErrorCode.RESPONSE_TOO_LARGE}
)
_MAX_PUBLIC_MESSAGE = 400


class CentralBankError(Exception):
    """Single public exception carrying a closed ErrorCode."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool | None = None,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        action, default_next = ERROR_METADATA[code]
        self.action = action
        self.next_step = default_next
        if retryable is None:
            self.retryable = code in {
                ErrorCode.RATE_LIMITED,
                ErrorCode.PROVIDER_UNAVAILABLE,
            }
        else:
            self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds

    def to_envelope(self) -> dict[str, Any]:
        """Return a closed, self-describing MCP error envelope (no stack traces)."""
        payload: dict[str, Any] = {
            "code": self.code.value,
            "retryable": self.retryable,
            "action": self.action.value,
            "next_step": self.next_step,
        }
        if self.code in _PUBLIC_MESSAGE_CODES:
            printable = "".join(c if c.isprintable() else " " for c in self.message)
            payload["message"] = printable[:_MAX_PUBLIC_MESSAGE]
        if self.retry_after_seconds is not None:
            payload["retry_after_seconds"] = self.retry_after_seconds
        return {"error": payload}
