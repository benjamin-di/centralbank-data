"""Verify closed ErrorCode taxonomy and self-describing error envelopes."""

from __future__ import annotations

from centralbank_data.errors import (
    ERROR_METADATA,
    CentralBankError,
    ErrorCode,
    PublicErrorAction,
)


def test_every_error_code_is_self_describing() -> None:
    valid_actions = {a.value for a in PublicErrorAction}
    for code in ErrorCode:
        assert code in ERROR_METADATA, f"Missing metadata for {code}"
        exc = CentralBankError(code, f"synthetic failure for {code.value}")
        env = exc.to_envelope()
        assert "error" in env
        err = env["error"]
        assert err["code"] == code.value
        assert isinstance(err["retryable"], bool)
        assert err["action"] in valid_actions
        assert isinstance(err["next_step"], str) and len(err["next_step"]) >= 15
        # Never leak raw exception message or stack traces into the public envelope
        assert "synthetic failure" not in str(err)
