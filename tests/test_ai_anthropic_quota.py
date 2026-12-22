"""Anthropic's errors about money, as opposed to request rates (Effect-TS/effect#11800, whose
``AnthropicClient.test.ts`` cases the first test ports, but for the reason of a spend limit's
429: Effect's is now ``QuotaExhaustedError``)."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportPrivateUsage=false
from typing import Any

import pytest
from oracle import test_anthropic_client as anthropic
from oracle._ai_http import meta, mock_json

from pyfect import testing
from pyfect.ai import ai_error as E

_SPEND_LIMIT = "enforced_spend_limit_reached"


@pytest.mark.parametrize("envelope", [{"request_id": None}, {}], ids=["envelope", "gateway"])
@pytest.mark.parametrize(
    ("status", "error", "reason", "code"),
    [
        pytest.param(
            429,
            {"type": "rate_limit_error", "details": {"error_code": _SPEND_LIMIT}},
            # A 429 is documented as a RateLimitError, and a program that then falls back to
            # another model must go on doing so in a patch release.
            E.RateLimitError,
            _SPEND_LIMIT,
            id="spend limit",
        ),
        pytest.param(402, {"type": "billing_error"}, E.QuotaExhaustedError, None, id="billing"),
        pytest.param(
            429,
            {"type": "rate_limit_error", "details": None},
            E.RateLimitError,
            None,
            id="rate limit",
        ),
    ],
)
@testing.effect
def test_the_reason_and_code_of_an_error(
    status: int, error: dict[str, Any], reason: type, code: str | None, envelope: dict[str, None]
):
    """AnthropicClient / maps Anthropic $status $error.type to $expected"""
    body = {"type": "error", "error": {"message": "no", **error}, **envelope}
    failed = yield from anthropic._create_error(mock_json(body, status=status))
    assert type(failed.reason) is reason
    assert meta(failed.reason.metadata, "anthropic", "errorType") == error["type"]
    assert meta(failed.reason.metadata, "anthropic", "errorCode") == code


@testing.effect
def test_details_of_another_shape_do_not_hide_the_message():
    error = {"type": "invalid_request_error", "message": "too long", "details": ["max_tokens"]}
    body = {"type": "error", "error": error, "request_id": "req_1"}
    failed = yield from anthropic._create_error(mock_json(body, status=400))
    assert meta(failed.reason.metadata, "anthropic") == {
        "errorType": "invalid_request_error",
        "requestId": "req_1",
    }
    assert "too long" in failed.reason.description
