"""The ``sql.connect`` span of each attempt to open a session.

It says what kind of failure ended the attempt, never in what words: a
message of the server or of libpq can quote the connection's settings."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import re
from typing import Any, Literal

import psycopg

from pyfect._core import Effect, _WithFiber
from pyfect._fiber import Fiber
from pyfect._primitives import Restore, uninterruptible_mask
from pyfect.clock import Clock
from pyfect.effect import void
from pyfect.exit import Exit, Failure, Success
from pyfect.exit import fail as exit_fail
from pyfect.result import Ok
from pyfect.scope import Scope
from pyfect.sql.error import AuthenticationError, SqlError, SqlErrorReason
from pyfect.sql.pg._resolve import ResolvedConfig
from pyfect.tracer._model import ExternalSpan, Span, SpanOptions
from pyfect.tracer._refs import TracerEnabled, TracerTimingEnabled
from pyfect.tracer._spans import make_span_unsafe

type FailureType = Literal["timeout", "refused", "auth", "other"]

_PROTOCOL_ERROR = re.compile(
    r"expected authentication request|received invalid|received unencrypted data|unexpected message"
)
"""What libpq says when the peer does not speak PostgreSQL's protocol."""


def _failure_type(reason: SqlErrorReason) -> FailureType:
    cause = reason.cause
    if isinstance(reason, AuthenticationError):
        return "auth"
    if isinstance(cause, (TimeoutError, psycopg.errors.ConnectionTimeout)):
        return "timeout"
    if isinstance(cause, psycopg.OperationalError) and not _PROTOCOL_ERROR.search(str(cause)):
        return "refused"
    return "other"


def _end(span: Span, exit: Exit[object, SqlError], now: int) -> None:
    ended: Exit[None, object] = Success(None)
    if isinstance(exit, Failure):
        if exit.cause.has_interrupts_only:
            ended = exit
        else:
            found = exit.cause.find_error()
            kind = _failure_type(found.value.reason) if isinstance(found, Ok) else "other"
            span.attribute("error.type", kind)
            ended = exit_fail(Exception(f"PgConnection: connect failed ({kind})"))
    span.end(now, ended)


def traced_connect[A](
    attempt: Effect[A, SqlError, Scope], resolved: ResolvedConfig, *, root: bool
) -> Effect[tuple[A, ExternalSpan | None], SqlError, Scope]:
    """``attempt`` in its span, and the span to link to (none while tracing is
    off). A ``root`` span has no parent: a pool opens its sessions on a fiber of
    its own, for whichever statement gets there first."""

    def body(fiber: Fiber[Any, Any]) -> Effect[tuple[A, ExternalSpan | None], SqlError, Scope]:
        if not fiber.get_ref(TracerEnabled):
            return attempt.map(lambda opened: (opened, None))
        clock = fiber.get_ref(Clock)
        timing = fiber.get_ref(TracerTimingEnabled)
        options: SpanOptions = {"kind": "client", "root": root, "attributes": _attributes(resolved)}

        def masked(restore: Restore) -> Effect[tuple[A, ExternalSpan | None], SqlError, Scope]:
            span = make_span_unsafe(fiber, "sql.connect", options)
            link = ExternalSpan(span.span_id, span.trace_id, span.sampled)

            def ended(exit: Exit[A, SqlError]) -> Effect[None]:
                _end(span, exit, clock.now_nanos_unsafe() if timing else 0)
                return void

            inside = attempt.with_parent_span(span, capture_stack_trace=False)
            return restore(inside).on_exit(ended).map(lambda opened: (opened, link))

        return uninterruptible_mask(masked)

    return _WithFiber(body)


def _attributes(resolved: ResolvedConfig) -> dict[str, object]:
    attributes: dict[str, object] = {
        "db.system.name": "postgresql",
        "db.namespace": resolved.database,
    }
    if not resolved.is_socket:
        attributes["server.address"] = resolved.host
        attributes["server.port"] = resolved.port
    return attributes


__all__ = ["FailureType", "traced_connect"]
