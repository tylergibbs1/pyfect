"""``retry_transient`` has one budget for a call, however its attempts fail
(Effect-TS/effect#11999)."""

from collections.abc import Callable
from typing import Any

import pytest

import pyfect as fx
from pyfect import schedule, testing
from pyfect.http import client as c
from pyfect.http import response
from pyfect.http.error import HttpClientError, TransportError
from pyfect.http.request import HttpClientRequest


def _client(answers: str) -> tuple[list[HttpClientError | None], c.HttpClientService[Any]]:
    """A client answering with each of ``answers`` in turn, the last one again and again:
    ``r`` a 502, ``R`` a 502 with a ``Retry-After`` of a minute, ``e`` a transport error; and
    the error of each attempt."""
    attempts: list[HttpClientError | None] = []

    def send(request: HttpClientRequest, *_: Any) -> Any:
        def attempt() -> Any:
            answer = answers[min(len(attempts), len(answers) - 1)]
            if answer == "e":
                attempts.append(HttpClientError(TransportError(request, OSError("reset"))))
                return fx.fail(attempts[-1])
            attempts.append(None)
            headers = {"retry-after": "60"} if answer == "R" else {}
            return fx.succeed(response.make(request, status=502, headers=headers))

        return fx.suspend(attempt)

    return attempts, c.make(send)


type Service = c.HttpClientService[Any]
type Retry = Callable[[Service], Service]


def _times(client: Service) -> Service:
    return client.retry_transient(times=2)


def _a_schedule(client: Service) -> Service:
    return client.retry_transient(schedule.recurs(2))


def _its_schedule(client: Service) -> Service:
    return client.retry_transient(schedule=schedule.recurs(2))


@pytest.mark.parametrize("retry", [_times, _a_schedule, _its_schedule])
@testing.effect
def test_shares_the_retry_limit_across_transient_responses_and_errors_by_default(retry: Retry):
    """shares the retry limit of $name across transient responses and errors by default"""
    attempts, client = _client("rre" * 9)
    error = yield from retry(client).get("http://test/").flip()
    assert len(attempts) == 3
    assert error is attempts[-1]


@testing.effect
def test_the_last_attempts_response_is_returned():
    attempts, client = _client("eer")
    answered = yield from client.retry_transient(times=2).get("http://test/")
    assert answered.status == 502
    assert len(attempts) == 3


@testing.effect
def test_the_schedule_goes_on_from_one_outcome_to_the_other():
    """The delays grow over the whole call: they do not start again when the outcome changes."""
    attempts, client = _client("rer")
    policy = schedule.exponential("1 second").while_(lambda metadata: metadata.attempt <= 3)
    retried = client.retry_transient(policy)
    fiber = yield from retried.get("http://test/").fork(start_immediately=True)
    for delay in ("1 second", "2 seconds", "4 seconds"):
        before = len(attempts)
        yield from testing.adjust(fx.duration.from_input_unsafe(delay) - fx.duration.millis(1))
        assert len(attempts) == before
        yield from testing.adjust("1 millis")
        assert len(attempts) == before + 1
    assert (yield from fiber.join()).status == 502


@testing.effect
def test_a_schedule_still_reads_the_response_or_the_error():
    """Its input is the outcome itself, and a ``Retry-After`` still delays the next attempt."""
    attempts, client = _client("Re")
    inputs: list[object] = []

    def read(metadata: schedule.InputMetadata[object]) -> bool:
        inputs.append(metadata.input)
        return True

    policy = schedule.recurs(2).while_(read)
    fiber = yield from (
        client.retry_transient(policy).get("http://test/").flip().fork(start_immediately=True)
    )
    yield from testing.adjust("59 seconds")
    assert len(attempts) == 1
    yield from testing.adjust("1 second")
    assert (yield from fiber.join()) is attempts[2]
    first, second = inputs[:2]
    assert isinstance(first, c.HttpClientResponse)
    assert second is attempts[1]
