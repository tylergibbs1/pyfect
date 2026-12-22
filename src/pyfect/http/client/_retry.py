"""Retrying transient failures (Effect's ``HttpClient.retryTransient``)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pyfect.duration import Duration, from_input_unsafe, millis, to_millis
from pyfect.duration import Input as DurationInput
from pyfect.effect import Effect, from_result
from pyfect.errors import TimeoutException
from pyfect.http.client._service import RetryOn
from pyfect.http.error import HttpClientError, StatusCodeError, TransportError
from pyfect.http.headers import parse_retry_after, retry_after_delay
from pyfect.http.response import HttpClientResponse
from pyfect.persistence.rate_limiter._store import clamp_adaptive_millis
from pyfect.pull import Pull
from pyfect.result import Err, Ok, Result
from pyfect.schedule import Schedule, forever
from pyfect.schedule._model import InputMetadata, StepFn, from_step, to_step

_TRANSIENT_STATUSES = frozenset((408, 429, 500, 502, 503, 504))


def is_transient_response(response: HttpClientResponse) -> bool:
    return response.status in _TRANSIENT_STATUSES


def is_transient_error(error: object) -> bool:
    """A timeout, a transport failure, or a transient status."""
    if isinstance(error, TimeoutException):
        return True
    if not isinstance(error, HttpClientError):
        return False
    reason = error.reason
    return isinstance(reason, TransportError) or (
        isinstance(reason, StatusCodeError) and is_transient_response(reason.response)
    )


def _retry_after_header(input: object) -> str | None:
    """The ``Retry-After`` of a response, or of the response of an ``HttpClientError``."""
    response = input.response if isinstance(input, HttpClientError) else input
    if not isinstance(response, HttpClientResponse):
        return None
    return response.headers.get("retry-after")


def retry_after_of(input: object, now_millis: float) -> Duration | None:
    """The ``Retry-After`` delay of a response (or of the response of an
    ``HttpClientError``), at least a millisecond."""
    return retry_after_from_header(_retry_after_header(input), now_millis)


def retry_after_at_most(max_delay: DurationInput) -> Callable[[InputMetadata[object]], bool]:
    """A ``Schedule.while_`` predicate (Effect's ``HttpClient.retryAfterAtMost``):
    true unless the input's valid ``Retry-After`` asks for longer than ``max_delay``,
    so ``retry_transient`` gives up instead of sleeping that long. The delay
    compared is the one asked for, before the millisecond floor and hour cap
    the retry itself applies."""
    limit = from_input_unsafe(max_delay)

    def at_most(metadata: InputMetadata[object]) -> bool:
        header = _retry_after_header(metadata.input)
        if header is None:
            return True
        match parse_retry_after(header):
            case Ok(value):
                return retry_after_delay(value, metadata.now) <= limit
            case _:
                return True

    return at_most


def retry_after_from_header(header: str | None, now_millis: float) -> Duration | None:
    """The delay a ``Retry-After`` value asks for, from a millisecond to an
    hour (Effect leaves it unbounded, so one response could park a request
    for good); ``None`` for a missing or invalid one (RFC 9110 treats it as
    absent)."""
    if header is None:
        return None
    match parse_retry_after(header):
        case Ok(value):
            return millis(clamp_adaptive_millis(to_millis(retry_after_delay(value, now_millis))))
        case _:
            return None


def with_retry_after[O, E, R](schedule: Schedule[O, Any, E, R]) -> Schedule[O, Any, E, R]:
    """``schedule``, waiting at least each input's ``Retry-After``."""

    def wrap(step: StepFn[O, Any, E, R]) -> StepFn[O, Any, E, R]:
        def run(now: float, input: Any) -> Pull[tuple[O, Duration], E, O, R]:
            retry_after = retry_after_of(input, now)
            if retry_after is None:
                return step(now, input)
            return step(now, input).map(lambda result: (result[0], max(result[1], retry_after)))

        return run

    return from_step(to_step(schedule).map(wrap))


def retry_transient(
    schedule: Schedule[Any, Any, Any, Any] | None,
    *,
    retry_on: RetryOn,
    while_: Callable[[Any], bool] | None,
    times: int | None,
) -> Callable[[Effect[HttpClientResponse, Any, Any]], Effect[HttpClientResponse, Any, Any]]:
    policy = _of_outcome(with_retry_after(forever if schedule is None else schedule))

    def is_transient(outcome: Result[HttpClientResponse, Any]) -> bool:
        match outcome:
            case Ok(response):
                return retry_on != "errors-only" and is_transient_response(response)
            case Err(error):
                return retry_on != "response-only" and (
                    is_transient_error(error) or (while_ is not None and while_(error))
                )

    # One loop over both outcomes, so responses and errors share ``times`` and the schedule.
    return lambda sending: (
        sending.result()
        .repeat(schedule=policy, times=times, while_=is_transient)
        .flat_map(from_result)
    )


def _of_outcome[O, E, R](schedule: Schedule[O, Any, E, R]) -> Schedule[O, Any, E, R]:
    """``schedule``, reading the response or the error in each ``Result``."""

    def read(step: StepFn[O, Any, E, R]) -> StepFn[O, Any, E, R]:
        return lambda now, outcome: step(now, outcome.merge())

    return from_step(to_step(schedule).map(read))


__all__ = [
    "is_transient_error",
    "is_transient_response",
    "retry_after_at_most",
    "retry_after_from_header",
    "retry_after_of",
    "with_retry_after",
]
