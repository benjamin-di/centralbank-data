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
        # Codes that may wrap upstream or local details never expose their message
        explains_input = code in {
            ErrorCode.INVALID_ARGUMENT,
            ErrorCode.NOT_FOUND,
            ErrorCode.RESPONSE_TOO_LARGE,
        }
        assert ("synthetic failure" in str(err)) is explains_input


def test_public_message_is_bounded_and_printable() -> None:
    exc = CentralBankError(ErrorCode.NOT_FOUND, "bad\x1b[31m\nvalue " + "x" * 5000)
    message = exc.to_envelope()["error"]["message"]
    assert len(message) <= 400 and message.isprintable()
