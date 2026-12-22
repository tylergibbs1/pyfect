"""An ``RpcClientError`` gives the cause its reason holds, so that a printed failure shows it
(Effect-TS/effect#11934)."""

from __future__ import annotations

import pickle

import pytest

from pyfect import cause as Cause
from pyfect import schema as S
from pyfect.http.error import HttpClientErrorSchema
from pyfect.rpc import RpcClientError
from pyfect.rpc.client_error import RpcClientDefect, RpcClientErrorReason
from pyfect.socket import SocketCloseError, SocketReadError
from pyfect.workers.worker_error import WorkerSpawnError

WHY = OSError("worker script missing")


def test_a_printed_cause_shows_the_original_worker_failure() -> None:
    """exposes the original worker failure to Cause.pretty"""
    reason = WorkerSpawnError(message="spawn failed", cause=WHY)
    error = RpcClientError(reason=reason)
    assert error.reason is reason
    assert error.message == "WorkerSpawnError: spawn failed"
    assert error.cause is WHY
    assert error.__cause__ is WHY
    assert "[cause]: OSError: worker script missing" in Cause.fail(error).pretty()


def test_the_cause_is_none_when_the_reason_has_none() -> None:
    """leaves cause undefined when the reason has no cause"""
    error = RpcClientError(reason=WorkerSpawnError(message="spawn failed"))
    assert error.cause is None
    assert error.__cause__ is None


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        (RpcClientDefect(message="Error decoding message", cause=WHY), WHY),
        (SocketReadError(cause=WHY), WHY),
        (HttpClientErrorSchema(kind="TransportError", cause=WHY), WHY),
        (SocketCloseError(code=1006), None),
        (RpcClientDefect(message="not an exception", cause="text"), "text"),
    ],
    ids=["defect", "socket", "http", "close", "not an exception"],
)
def test_every_kind_of_reason_gives_its_cause(
    reason: RpcClientErrorReason, expected: object
) -> None:
    error = RpcClientError(reason=reason)
    assert error.cause is expected
    assert error.__cause__ is (expected if isinstance(expected, BaseException) else None)


def test_the_encoding_and_equality_are_those_of_the_reason_alone() -> None:
    reason = WorkerSpawnError(message="spawn failed", cause=WHY)
    error = RpcClientError(reason=reason)
    assert S.encode_sync(RpcClientError)(error) == {
        "_tag": "RpcClientError",
        "reason": S.encode_sync(WorkerSpawnError)(reason),
    }
    assert error == RpcClientError(reason=reason)
    assert repr(error) == f"RpcClientError(reason={reason!r})"
    assert pickle.loads(pickle.dumps(error)).message == error.message
