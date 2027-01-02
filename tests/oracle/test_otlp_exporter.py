"""Ports of Effect's ``OtlpExporter.test.ts``.

Each test's docstring is the Effect test title. ``OtlpExporter.make`` is
``otlp_exporter.make``, its ``Flusher`` is ``otlp_exporter.Flusher`` and
``layerFlusher`` is ``layer_flusher``. Durations are seconds. The
exporter's User-Agent names pyfect and Python
(``OTel-OTLP-Exporter-Python-Pyfect-<label>/<version>``) where Effect's
names Effect and JavaScript. A ``Response`` whose ``bodyUsed`` Effect
checks is a response whose body stream records that it was read.
"""

from __future__ import annotations

import asyncio
import gc
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal, Never

import pytest
from _timing import HANG_SECONDS

import pyfect as fx
from pyfect import config_provider, duration, layer, logger, metric, stream, testing
from pyfect._version import VERSION
from pyfect.clock import Clock, ClockService, current_time_millis
from pyfect.duration import Duration
from pyfect.duration import Input as DurationInput
from pyfect.http import body as http_body
from pyfect.http import client, response
from pyfect.http.body import HttpBody
from pyfect.http.client import HttpClient, HttpClientError, HttpClientService
from pyfect.http.request import HttpClientRequest
from pyfect.http.response import HttpClientResponse
from pyfect.latch import Latch
from pyfect.logger import Logger, LogLevel, Options
from pyfect.observability import (
    otlp,
    otlp_exporter,
    otlp_logger,
    otlp_metrics,
    otlp_serialization,
    otlp_tracer,
)
from pyfect.scope import CloseableScope, Scope, Strategy

from ._otlp import client_layer, collector, with_status

type Client = HttpClientService[HttpClientError]


def _make_exporter(
    http: Client,
    *,
    export_interval: DurationInput = "1 hour",
    max_batch_size: int | Literal["disabled"] = 1,
    shutdown_timeout: DurationInput = "1 second",
    max_queue_size: int | None = None,
    concurrency: int | Literal["unbounded"] = 4,
    on_drop: Callable[[int], object] | None = None,
    body: Any = None,
    headers: dict[str, str] | None = None,
):
    def payload(items: list[Any]) -> tuple[HttpBody, fx.Effect[None]]:
        made = body(items) if body is not None else http_body.EMPTY
        return made, fx.void

    return (
        otlp_exporter.make(
            label="OtlpExporterTest",
            url="http://localhost:4318/v1/logs",
            headers=headers,
            export_interval=export_interval,
            max_batch_size=max_batch_size,
            body=payload,
            shutdown_timeout=shutdown_timeout,
            max_queue_size=max_queue_size,
            concurrency=concurrency,
            on_drop=on_drop,
        )
        .pipe(fx.provide_service(HttpClient, http))
        .pipe(layer.provide(otlp_exporter.layer_flusher))
    )


def _make_exporter_raw(
    max_batch_size: int | Literal["disabled"] = 1,
    body: Any = None,
    export_interval: DurationInput = "1 hour",
    *,
    max_queue_size: int | None = None,
    concurrency: int | Literal["unbounded"] = 4,
    on_drop: Callable[[int], object] | None = None,
    export_empty: bool = False,
):
    def payload(items: list[Any]) -> tuple[HttpBody, fx.Effect[None]]:
        return (body(items) if body is not None else http_body.EMPTY), fx.void

    return otlp_exporter.make(
        label="OtlpExporterTest",
        url="http://localhost:4318/v1/logs",
        headers=None,
        export_interval=export_interval,
        max_batch_size=max_batch_size,
        body=payload,
        shutdown_timeout="1 second",
        max_queue_size=max_queue_size,
        concurrency=concurrency,
        on_drop=on_drop,
        export_empty=export_empty,
    )


def _retrying_client(retry_after: str | None) -> tuple[list[int], Client]:
    """Answers the first request 429 (with ``retry_after``), then 200."""
    attempts = [0]

    def answer(request: HttpClientRequest) -> HttpClientResponse:
        attempts[0] += 1
        if attempts[0] == 1:
            headers = {} if retry_after is None else {"retry-after": retry_after}
            return response.make(request, status=429, headers=headers)
        return response.make(request)

    _, http = collector(answer)
    return attempts, http


def _yield_now_n(times: int) -> fx.Effect[None]:
    return fx.for_each(range(times), lambda _: fx.yield_now()).as_void()


def _controlled_client(count: int):
    """Each request waits for its release deferred, counting interrupts."""

    @fx.gen
    def build():
        started = yield from fx.for_each(range(count), lambda _: fx.Deferred[None].make())
        releases = yield from fx.for_each(range(count), lambda _: fx.Deferred[None].make())
        interrupted = yield from fx.Ref.make(0)
        index = 0

        def post(
            requests: fx.Effect[HttpClientRequest, Any, Any],
        ) -> fx.Effect[HttpClientResponse, HttpClientError]:
            @fx.gen
            def send():
                nonlocal index
                request = yield from requests
                mine = index
                index += 1
                yield from started[mine].succeed(None)
                yield from releases[mine].wait().on_interrupt(interrupted.update(lambda n: n + 1))
                return response.make(request)

            return send

        return client.make_with(post, fx.succeed), interrupted, releases, started

    return build


@testing.effect
def test_appends_the_versioned_exporter_user_agent_to_a_user_supplied_value():
    """appends the versioned exporter User-Agent to a user-supplied value"""
    seen, http = collector()

    @fx.gen
    def push():
        exporter = yield from _make_exporter(
            http, headers={"UsEr-AgEnT": "my-app/1.0"}, max_batch_size=10
        )
        exporter.push({"value": 1})

    yield from fx.scoped(push)
    assert [request.headers.get("user-agent") for request in seen.requests] == [
        f"my-app/1.0 OTel-OTLP-Exporter-Python-Pyfect-OtlpExporterTest/{VERSION}"
    ]


@testing.effect
def test_allows_an_in_flight_timer_export_to_finish_during_shutdown():
    """allows an in-flight timer export to finish during shutdown"""
    scope = fx.CloseableScope()
    http, _, releases, started = yield from _controlled_client(1)
    exporter = yield from _make_exporter(http, export_interval="1 second", max_batch_size=10).pipe(
        fx.scope.provide(scope)
    )
    exporter.push({"value": 1})
    yield from testing.adjust("1 second")
    yield from started[0].wait()

    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from fx.yield_now()
    assert close_fiber.poll_unsafe() is None

    yield from releases[0].succeed(None)
    yield from close_fiber.join()


@testing.effect
def test_waits_for_each_periodic_export_before_starting_the_next_interval():
    """waits for each periodic export before starting the next interval"""
    scope = fx.CloseableScope()
    http, _, releases, started = yield from _controlled_client(3)
    exporter = yield from _make_exporter(
        http, export_interval="1 second", max_batch_size="disabled"
    ).pipe(fx.scope.provide(scope))
    exporter.push({"value": 1})
    yield from testing.adjust("1 second")
    yield from started[0].wait()

    yield from testing.adjust("1 second")
    assert not (yield from started[1].is_done())

    yield from releases[0].succeed(None)
    exporter.push({"value": 2})
    yield from testing.adjust("1 second")
    yield from started[1].wait()

    exporter.push({"value": 3})
    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from releases[1].succeed(None)
    yield from started[2].wait()
    yield from releases[2].succeed(None)
    yield from close_fiber.join()


@dataclass
class _CountingClock:
    """The test clock, counting the sleeps still pending."""

    inner: ClockService
    pending: int = 0

    def current_time_millis_unsafe(self) -> float:
        return self.inner.current_time_millis_unsafe()

    def monotonic_unsafe(self) -> float:
        return self.inner.monotonic_unsafe()

    def now_nanos_unsafe(self) -> int:
        return self.inner.now_nanos_unsafe()

    def monotonic_nanos_unsafe(self) -> int:
        return self.inner.monotonic_nanos_unsafe()

    def sleep(self, duration: Duration) -> fx.Effect[None]:
        def start() -> fx.Effect[None]:
            self.pending += 1
            return self.inner.sleep(duration).ensuring(fx.sync(self._done))

        return fx.suspend(start)

    def _done(self) -> None:
        self.pending -= 1


class _ActiveFibers:
    def __init__(self) -> None:
        self.active = 0

    def record_fiber_start(self, context: Any) -> None:
        self.active += 1

    def record_fiber_end(self, context: Any, exit: Any) -> None:
        self.active -= 1


@testing.effect
def test_keeps_no_background_fiber_with_an_infinite_interval():
    """keeps no background fiber with an infinite interval (Effect main, #10556)"""
    fibers = _ActiveFibers()
    seen, http = with_status(200)

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(2, None, duration.infinity)
        flusher = yield from otlp_exporter.Flusher()
        assert fibers.active == 0

        exporter.push({"value": 1})
        yield from flusher.flush
        assert len(seen.requests) == 1

        exporter.push({"value": 2})
        exporter.push({"value": 3})
        yield from _yield_now_n(3)
        assert fibers.active == 0
        assert len(seen.requests) == 2

        exporter.push({"value": 4})

    yield from _with_flusher(program, http).pipe(
        fx.provide_service(metric.FiberRuntimeMetrics, fibers)
    )
    assert len(seen.requests) == 3


@testing.effect
def test_keeps_an_export_timer_pending_only_while_telemetry_is_buffered():
    """keeps an export timer pending only while telemetry is buffered"""
    seen, http = with_status(200)
    counting = _CountingClock((yield from Clock()))

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10).pipe(fx.provide_service(Clock, counting))
        flusher = yield from otlp_exporter.Flusher()
        yield from _yield_now_n(3)
        assert counting.pending == 0

        exporter.push({"value": 1})
        yield from _yield_now_n(3)
        assert counting.pending == 1
        yield from testing.adjust("1 hour")
        assert len(seen.requests) == 1
        assert counting.pending == 0

        exporter.push({"value": 2})
        yield from flusher.flush
        yield from _yield_now_n(3)
        assert len(seen.requests) == 2
        assert counting.pending == 0

    yield from _with_flusher(program, http)


@testing.effect
def test_exports_again_once_the_disabled_window_has_passed():
    """exports again once the disabled window has passed"""
    seen, http = with_status(400)

    @fx.gen
    def program():
        exporter = yield from _make_exporter(http, export_interval="1 second", max_batch_size=10)
        exporter.push({"value": 1})
        yield from testing.adjust("1 second")
        assert len(seen.requests) == 1

        yield from testing.adjust("61 seconds")
        exporter.push({"value": 2})
        yield from testing.adjust("1 second")
        assert len(seen.requests) == 2

    yield from fx.scoped(program)


@testing.effect
def test_allows_an_in_flight_batch_export_to_finish_during_shutdown():
    """allows an in-flight batch export to finish during shutdown"""
    scope = fx.CloseableScope()
    http, _, releases, started = yield from _controlled_client(1)
    exporter = yield from _make_exporter(http).pipe(fx.scope.provide(scope))
    exporter.push({"value": 1})
    yield from started[0].wait()

    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from fx.yield_now()
    assert close_fiber.poll_unsafe() is None

    yield from releases[0].succeed(None)
    yield from close_fiber.join()


@testing.effect
def test_exports_remaining_telemetry_and_waits_for_all_requests_on_parallel_scope_shutdown():
    """exports remaining telemetry concurrently and waits for all requests on parallel scope shutdown"""  # noqa: E501
    scope = fx.CloseableScope("parallel")
    http, interrupted, releases, started = yield from _controlled_client(2)
    batches: list[list[int]] = []

    def body(items: list[Any]) -> HttpBody:
        batches.append([item["value"] for item in items])
        return http_body.EMPTY

    exporter = yield from _make_exporter(http, max_batch_size=2, body=body).pipe(
        fx.scope.provide(scope)
    )
    exporter.push({"value": 1})
    exporter.push({"value": 2})
    yield from started[0].wait()
    exporter.push({"value": 3})

    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from started[1].wait()
    assert (yield from interrupted.get()) == 0
    assert batches == [[1, 2], [3]]

    # Complete out of order: finishing batch 1 must not let shutdown return before batch 0.
    yield from releases[1].succeed(None)
    yield from _yield_now_n(3)
    assert close_fiber.poll_unsafe() is None

    yield from releases[0].succeed(None)
    yield from close_fiber.join()


@testing.effect
def test_bounds_shutdown_waiting_and_interrupts_remaining_requests():
    """bounds shutdown waiting and interrupts remaining requests"""
    scope = fx.CloseableScope()
    http, interrupted, _, started = yield from _controlled_client(1)
    exporter = yield from _make_exporter(http).pipe(fx.scope.provide(scope))
    exporter.push({"value": 1})
    yield from started[0].wait()

    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from testing.adjust("1 second")
    yield from close_fiber.join()
    assert (yield from interrupted.get()) == 1


def _values(batches: list[list[int]]) -> Callable[[list[Any]], HttpBody]:
    """A ``body`` that records the ``value`` of each item."""

    def body(items: list[Any]) -> HttpBody:
        batches.append([item["value"] for item in items])
        return http_body.EMPTY

    return body


@testing.effect
def test_does_not_initiate_or_wait_for_delivery_when_disabled():
    """does not initiate or wait for delivery when disabled"""
    scope = fx.CloseableScope()
    http, _, releases, started = yield from _controlled_client(1)
    attempts = 0
    dropped: list[int] = []

    def post(
        requests: fx.Effect[HttpClientRequest, Any, Any],
    ) -> fx.Effect[HttpClientResponse, HttpClientError]:
        @fx.gen
        def send():
            nonlocal attempts
            request = yield from requests
            attempts += 1
            yield from http.execute(request)
            return response.make(request, status=400)

        return send

    @fx.gen
    def program():
        flusher = yield from otlp_exporter.Flusher()
        exporter = yield from _make_exporter_raw(
            max_queue_size=4, concurrency=1, on_drop=dropped.append
        ).pipe(fx.scope.provide(scope))
        exporter.push({"value": 1})
        yield from started[0].wait()
        exporter.push({"value": 2})
        flush_fiber = yield from flusher.flush.fork()
        yield from _yield_now_n(2)
        assert flush_fiber.poll_unsafe() is None

        yield from releases[0].succeed(None)
        yield from flush_fiber.join()
        exporter.push({"value": 3})

        # After the cooldown, an idle flush must not hang on the discarded items.
        yield from testing.adjust("61 seconds")
        yield from flusher.flush
        assert attempts == 1

        yield from scope.close(fx.Success(None))
        assert attempts == 1
        assert dropped == []

    yield from _with_flusher(program, client.make_with(post, fx.succeed))


class _Siblings:
    """A client whose first request (A) answers 200 and whose second (B) answers 400, each
    once it is released."""

    def __init__(self) -> None:
        self.started = [fx.Deferred[None]() for _ in range(2)]
        self.releases = [fx.Deferred[None]() for _ in range(2)]
        self.requests = 0
        self.interrupted: list[int] = []

    def post(
        self, requests: fx.Effect[HttpClientRequest, Any, Any]
    ) -> fx.Effect[HttpClientResponse, HttpClientError]:
        @fx.gen
        def send():
            request = yield from requests
            mine = self.requests
            self.requests += 1
            yield from self.started[mine].succeed(None)
            noted = fx.sync(lambda: self.interrupted.append(mine))
            yield from self.releases[mine].wait().on_interrupt(noted)
            return response.make(request, status=200 if mine == 0 else 400)

        return send


@pytest.mark.parametrize("phase", ["before", "during"])
@testing.effect
def test_waits_for_a_healthy_in_flight_sibling_on_flush_and_shutdown_around_a_cooldown(phase: str):
    """waits for a healthy in-flight sibling on flush and shutdown ${phase} cooldown"""
    scope = fx.CloseableScope()
    siblings = _Siblings()
    release_a, release_b = siblings.releases
    batches: list[list[int]] = []
    dropped: list[int] = []

    @fx.gen
    def program():
        flusher = yield from otlp_exporter.Flusher()
        exporter = yield from _make_exporter_raw(
            1, _values(batches), max_queue_size=4, concurrency=2, on_drop=dropped.append
        ).pipe(fx.scope.provide(scope))

        # A (healthy) and B (failing) are in flight; the third item is queued behind both.
        exporter.push({"value": 1})
        exporter.push({"value": 2})
        yield from fx.for_each(siblings.started, lambda started: started.wait())
        exporter.push({"value": 3})
        if phase == "during":
            yield from release_b.succeed(None)
            yield from _yield_now_n(3)
            exporter.push({"value": 4})

        flush_fiber = yield from flusher.flush.fork()
        yield from _yield_now_n(2)
        close_fiber = yield from scope.close(fx.Success(None)).fork()
        yield from _yield_now_n(2)
        yield from testing.adjust("800 millis")
        if phase == "before":
            yield from release_b.succeed(None)
        yield from testing.adjust("199 millis")
        yield from _yield_now_n(3)
        assert siblings.interrupted == []
        assert flush_fiber.poll_unsafe() is None
        assert close_fiber.poll_unsafe() is None

        if phase == "before":
            # The shutdown's second runs out: the cooldown did not restart it.
            yield from testing.adjust("1 millis")
            yield from _yield_now_n(3)
            assert close_fiber.poll_unsafe() is not None
        else:
            yield from release_a.succeed(None)
        yield from flush_fiber.join()
        yield from close_fiber.join()
        assert siblings.interrupted == ([0] if phase == "before" else [])

    yield from _with_flusher(program, client.make_with(siblings.post, fx.succeed))
    assert batches == [[1], [2]]
    assert dropped == []


@testing.effect
def test_bounds_the_queue_apart_from_batches_in_flight_and_caps_concurrency():
    """bounds pending queue separately from in-flight batches and caps concurrency including retries"""  # noqa: E501
    scope = fx.CloseableScope()
    started = yield from fx.for_each(range(4), lambda _: fx.Deferred[None].make())
    releases = yield from fx.for_each(range(4), lambda _: fx.Deferred[None].make())
    in_flight = most_in_flight = attempt = 0
    batches: list[list[int]] = []
    dropped: list[int] = []

    def post(
        requests: fx.Effect[HttpClientRequest, Any, Any],
    ) -> fx.Effect[HttpClientResponse, HttpClientError]:
        @fx.gen
        def send():
            nonlocal in_flight, most_in_flight, attempt
            request = yield from requests
            in_flight += 1
            most_in_flight = max(most_in_flight, in_flight)
            current = attempt
            attempt += 1
            if current < 4:
                yield from started[current].succeed(None)
                yield from releases[current].wait()
            in_flight -= 1
            # The first request answers 500 once: its retry keeps its place.
            return response.make(request, status=500 if current == 0 else 200)

        return send

    exporter = yield from _make_exporter(
        client.make_with(post, fx.succeed),
        max_batch_size=2,
        max_queue_size=3,
        concurrency=2,
        on_drop=dropped.append,
        body=_values(batches),
    ).pipe(fx.scope.provide(scope))

    # Both places are taken, by [1, 2] and [3, 4].
    exporter.push({"value": 1})
    exporter.push({"value": 2})
    yield from started[0].wait()
    exporter.push({"value": 3})
    exporter.push({"value": 4})
    yield from started[1].wait()

    # The queue still holds 3 before it drops any.
    for value in (5, 6, 7, 8, 9):
        exporter.push({"value": value})
    assert dropped == [1, 1]
    assert not (yield from started[2].is_done())

    # [1, 2] waits a second for its retry and keeps its place, so [5, 6] can't start.
    yield from releases[0].succeed(None)
    yield from _yield_now_n(3)
    assert batches == [[1, 2], [3, 4]]
    assert not (yield from started[2].is_done())

    # [3, 4] settles first and makes room for the next batch.
    yield from releases[1].succeed(None)
    yield from started[2].wait()
    assert batches == [[1, 2], [3, 4], [5, 6]]

    yield from testing.adjust("1 second")
    yield from started[3].wait()
    yield from releases[3].succeed(None)
    yield from releases[2].succeed(None)

    # The shutdown sends what is left.
    yield from scope.close(fx.Success(None))
    assert batches == [[1, 2], [3, 4], [5, 6], [7]]
    assert most_in_flight == 2
    assert dropped == [1, 1]


@testing.effect
def test_serializes_overlapping_timer_and_threshold_exports_when_concurrency_is_1():
    """serializes overlapping timer and threshold exports when concurrency is 1"""
    scope = fx.CloseableScope()
    http, _, releases, started = yield from _controlled_client(2)
    batches: list[list[int]] = []
    exporter = yield from _make_exporter(
        http, export_interval="1 second", max_batch_size=2, concurrency=1, body=_values(batches)
    ).pipe(fx.scope.provide(scope))

    # The first item starts the interval, the second fills a batch.
    exporter.push({"value": 1})
    exporter.push({"value": 2})
    yield from started[0].wait()

    # The interval ends with [1, 2] still in flight.
    exporter.push({"value": 3})
    yield from testing.adjust("1 second")
    yield from _yield_now_n(3)
    assert not (yield from started[1].is_done())
    assert batches == [[1, 2]]

    yield from releases[0].succeed(None)
    yield from started[1].wait()
    assert batches == [[1, 2], [3]]
    yield from releases[1].succeed(None)
    yield from scope.close(fx.Success(None))


@testing.effect
def test_allows_unbounded_concurrency_when_explicitly_configured():
    """allows unbounded concurrency when explicitly configured"""
    scope = fx.CloseableScope()
    http, _, releases, started = yield from _controlled_client(5)
    exporter = yield from _make_exporter(http, concurrency="unbounded").pipe(
        fx.scope.provide(scope)
    )
    for value in range(5):
        exporter.push({"value": value})
    # All 5, more than the default 4, are in flight together.
    yield from fx.for_each(started, lambda request: request.wait())
    yield from fx.for_each(releases, lambda release: release.succeed(None))
    yield from scope.close(fx.Success(None))


@testing.effect
def test_returns_from_scope_close_at_shutdown_timeout_even_with_an_uninterruptible_client():
    """returns from scope close at shutdownTimeout even with an uninterruptible client"""
    scope = fx.CloseableScope()
    started = yield from fx.for_each(range(2), lambda _: fx.Deferred[None].make())
    gate = yield from fx.Deferred[None].make()
    index = 0
    batches: list[list[int]] = []
    dropped: list[int] = []

    def post(
        requests: fx.Effect[HttpClientRequest, Any, Any],
    ) -> fx.Effect[HttpClientResponse, HttpClientError]:
        @fx.gen
        def send():
            nonlocal index
            request = yield from requests
            mine = index
            index += 1
            if mine < len(started):
                yield from started[mine].succeed(None)
            yield from gate.wait().uninterruptible()
            return response.make(request)

        return send

    exporter = yield from _make_exporter(
        client.make_with(post, fx.succeed),
        max_queue_size=4,
        concurrency=2,
        shutdown_timeout="40 millis",
        on_drop=dropped.append,
        body=_values(batches),
    ).pipe(fx.scope.provide(scope))
    exporter.push({"value": 1})
    exporter.push({"value": 2})
    yield from started[0].wait()
    yield from started[1].wait()
    exporter.push({"value": 3})

    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from testing.adjust("40 millis")
    yield from close_fiber.join()
    assert not (yield from gate.is_done())

    # What was queued stays unsent once the requests end.
    yield from gate.succeed(None)
    yield from _yield_now_n(5)
    assert batches == [[1], [2]]
    assert dropped == []


@testing.effect
def test_normalizes_limits_without_wedging_or_unbounding():
    """normalizes fractional maxBatchSize and NaN limits without wedging or unbounding

    Counts are ``int``s here, so a batch of 0 and 0 exports at a time stand for what Effect
    normalizes to 1, and a default queue for its NaN."""
    _, http = with_status(200)
    batches: list[list[int]] = []
    dropped: list[int] = []

    @fx.gen
    def program():
        smallest = yield from _make_exporter(
            http, max_batch_size=0, concurrency=0, body=_values(batches)
        )
        smallest.push({"value": 1})
        smallest.push({"value": 2})

        bounded = yield from _make_exporter(http, max_batch_size="disabled", on_drop=dropped.append)
        for value in range(2049):
            bounded.push({"value": value})

    yield from fx.scoped(program)
    assert batches == [[1], [2]]
    assert dropped == [1]


def _retry_case(retry_after: str | None, first: float, second: float):
    @fx.gen
    def run():
        attempts, http = _retrying_client(retry_after)
        exporter = yield from _make_exporter(http)
        exporter.push({"value": 1})
        yield from _yield_now_n(3)
        assert attempts[0] == 1

        yield from testing.adjust(fx.duration.seconds(first))
        yield from _yield_now_n(2)
        assert attempts[0] == 1

        yield from testing.adjust(fx.duration.seconds(second))
        yield from _yield_now_n(2)
        assert attempts[0] == 2

    return run


@testing.effect
def test_retries_status_429_with_numeric_retry_after_delay():
    """retries status 429 with numeric retry-after delay"""
    yield from _retry_case("2", 1, 1)


@testing.effect
def test_retries_status_429_with_http_date_retry_after_delay():
    """retries status 429 with HTTP-date retry-after delay"""
    yield from _retry_case("Thu, 01 Jan 1970 00:01:00 GMT", 5, 55)


@testing.effect
def test_uses_fallback_retry_after_delay_when_header_is_non_numeric():
    """uses fallback retry-after delay when header is non-numeric"""
    yield from _retry_case("soon", 4, 1)


@testing.effect
def test_uses_fallback_retry_after_delay_when_header_is_negative():
    """uses fallback retry-after delay when header is negative"""
    yield from _retry_case("-5", 4, 1)


@testing.effect
def test_uses_fallback_retry_after_delay_when_header_is_missing():
    """uses fallback retry-after delay when header is missing"""
    yield from _retry_case(None, 4, 1)


def _with_flusher(eff: fx.Effect[Any, Any, Any], http: Client) -> fx.Effect[Any, Any, Any]:
    return fx.scoped(
        eff.pipe(fx.provide_service(HttpClient, http)).pipe(
            layer.provide(otlp_exporter.layer_flusher)
        )
    )


@testing.effect
def test_exports_buffered_items_without_advancing_to_the_export_interval():
    """flush exports buffered items without advancing to the export interval"""
    seen, http = with_status(200)

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        before = yield from current_time_millis()
        exporter.push({"value": 1})
        yield from flusher.flush
        assert (yield from current_time_millis()) == before
        assert len(seen.requests) == 1

    yield from _with_flusher(program, http)


class _Responses:
    """Answers 429 first, then 200, each with a body that records its read."""

    def __init__(self) -> None:
        self.used: list[bool] = []

    def answer(self, request: HttpClientRequest) -> HttpClientResponse:
        index = len(self.used)
        self.used.append(False)

        def read() -> bytes:
            self.used[index] = True
            return b"body"

        body = stream.from_effect(fx.sync(read))
        status = 429 if index == 0 else 200
        return response.make(request, body, status=status, headers={"retry-after": "1"})


@pytest.mark.parametrize("filter_status", [False, True], ids=["", "from a status-filtered client"])
@testing.effect
def test_drains_a_429_response_before_retrying(filter_status: bool):
    """flush drains a 429 response before retrying${filterStatus ? " from a status-filtered client" : ""}"""  # noqa: E501
    responses = _Responses()
    _, raw = collector(responses.answer)
    http = raw.filter_status_ok() if filter_status else raw

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        flush = yield from flusher.flush.fork()
        yield from _yield_now_n(3)
        assert responses.used == [True]

        yield from testing.adjust("1 second")
        yield from flush.join()
        assert responses.used == [True, True]

    yield from _with_flusher(program, http)


@testing.effect
def test_keeps_exporting_when_reading_a_successful_response_body_fails():
    """flush keeps exporting when reading a successful response body fails"""
    seen, http = collector(
        lambda request: response.make(request, stream.fail(Exception("body read failed")))
    )

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        yield from flusher.flush
        exporter.push({"value": 2})
        yield from flusher.flush
        assert len(seen.requests) == 2

    yield from _with_flusher(program, http)


@pytest.mark.parametrize("status", [200, 400])
@testing.effect
def test_a_flush_ends_when_a_response_body_never_does(status: int):
    """(pyfect) Of a response that never closes, as in Effect's ``OtlpMetrics.test.ts``, no more
    than 64 KiB is read, whether the collector took the batch or refused it."""
    endless = stream.make(b"x" * (64 * 1024 + 1)).concat(stream.never)
    seen, http = collector(lambda request: response.make(request, endless, status=status))

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        flush = yield from flusher.flush.fork()
        yield from _yield_now_n(50)
        ended = flush.poll_unsafe() is not None
        yield from flush.interrupt()
        assert ended
        assert len(seen.requests) == 1

    yield from _with_flusher(program, http)


@testing.effect
def test_a_batch_is_delivered_before_the_response_body_is_read():
    """(pyfect) As in Effect, ``body``'s effect doesn't wait for the response's body: an export
    cut short during that read would otherwise have delta metrics sent again."""
    scope = fx.CloseableScope()
    _, http = collector(lambda request: response.make(request, stream.never))
    delivered: list[None] = []

    @fx.gen
    def program():
        exporter = yield from otlp_exporter.make(
            label="OtlpExporterTest",
            url="http://localhost:4318/v1/logs",
            headers=None,
            export_interval="1 hour",
            max_batch_size=10,
            body=lambda _items: (http_body.EMPTY, fx.sync(lambda: delivered.append(None))),
            shutdown_timeout="1 second",
        ).pipe(fx.scope.provide(scope))
        exporter.push({"value": 1})
        close_fiber = yield from scope.close(fx.Success(None)).fork()
        yield from testing.adjust("1 second")
        yield from close_fiber.join()
        assert len(delivered) == 1

    yield from _with_flusher(program, http)


@testing.effect
def test_does_not_export_empty_payloads_when_batching_is_disabled():
    """flush does not export empty payloads when batching is disabled"""
    _, http = with_status(200)
    payloads: list[list[Any]] = []

    def body(items: list[Any]) -> HttpBody:
        payloads.append(items)
        return http_body.EMPTY

    @fx.gen
    def program():
        yield from _make_exporter_raw("disabled", body)
        flusher = yield from otlp_exporter.Flusher()
        yield from flusher.flush

    yield from _with_flusher(program, http)
    assert payloads == []


@testing.effect
def test_exports_buffered_items_once_when_batching_is_disabled():
    """flush exports buffered items once when batching is disabled"""
    _, http = with_status(200)
    payloads: list[list[Any]] = []

    def body(items: list[Any]) -> HttpBody:
        payloads.append(items)
        return http_body.EMPTY

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw("disabled", body)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        yield from flusher.flush
        yield from flusher.flush

    yield from _with_flusher(program, http)
    assert payloads == [[{"value": 1}]]


@testing.effect
def test_shares_one_registry_across_traces_logs_and_metrics():
    """flush shares one registry across traces, logs and metrics"""
    seen, http = with_status(200)
    signals = (
        layer.merge(
            otlp_tracer.layer(
                url="http://localhost:4318/v1/traces",
                resource={"service_name": "test"},
                export_interval="1 hour",
                max_batch_size=100,
            ),
            otlp_logger.layer(
                url="http://localhost:4318/v1/logs",
                resource={"service_name": "test"},
                export_interval="1 hour",
                max_batch_size=100,
                merge_with_existing=False,
            ),
            otlp_metrics.layer(
                url="http://localhost:4318/v1/metrics",
                resource={"service_name": "test"},
                export_interval="1 hour",
            ),
        )
        .pipe(layer.provide(otlp_serialization.layer_json))
        .pipe(layer.provide_merge(client_layer(http)))
    )

    @fx.gen
    def program():
        yield from fx.log("flush test")
        yield from metric.counter("otlp_flush_test").update(1)
        yield from fx.void.with_span("flush test")
        flusher = yield from otlp_exporter.Flusher()
        yield from flusher.flush
        assert sorted(seen.urls) == [
            "http://localhost:4318/v1/logs",
            "http://localhost:4318/v1/metrics",
            "http://localhost:4318/v1/traces",
        ]

    yield from program.pipe(layer.provide(signals))


@testing.effect
def test_otlp_layer_from_config_flushes_enabled_signals_when_one_is_disabled():
    """flush Otlp.layerFromConfig flushes enabled signals when one is disabled"""
    seen, http = with_status(200)
    env = {
        "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318",
        "OTEL_LOGS_EXPORTER": "otlp",
        "OTEL_METRICS_EXPORTER": "otlp",
        "OTEL_TRACES_EXPORTER": "none",
        "OTEL_BLRP_SCHEDULE_DELAY": "3600000",
        "OTEL_METRIC_EXPORT_INTERVAL": "3600000",
    }
    signals = (
        otlp.layer_from_config(resource={"service_name": "test"}, logger_merge_with_existing=False)
        .pipe(layer.provide(otlp_serialization.layer_json))
        .pipe(layer.provide(client_layer(http)))
        .pipe(layer.provide(config_provider.layer(config_provider.from_env(env))))
    )

    @fx.gen
    def program():
        yield from fx.log("flush test")
        yield from metric.counter("otlp_flush_test").update(1)
        yield from fx.void.with_span("flush test")
        flusher = yield from otlp_exporter.Flusher()
        yield from flusher.flush
        assert sorted(seen.urls) == [
            "http://localhost:4318/v1/logs",
            "http://localhost:4318/v1/metrics",
        ]

    yield from program.pipe(layer.provide(signals))


@testing.effect
def test_is_a_no_op_while_the_exporter_is_disabled():
    """flush is a no-op while the exporter is disabled"""
    seen, http = with_status(400)

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        yield from flusher.flush
        assert len(seen.requests) == 1
        exporter.push({"value": 2})
        yield from flusher.flush
        assert len(seen.requests) == 1

    yield from _with_flusher(program, http)


@testing.effect
def test_deregisters_an_exporter_when_its_scope_closes():
    """flush deregisters an exporter when its scope closes"""
    seen, http = with_status(200)

    @fx.gen
    def program():
        flusher = yield from otlp_exporter.Flusher()
        scope = fx.CloseableScope()
        exporter = (
            yield from _make_exporter_raw("disabled")
            .pipe(fx.provide_service(HttpClient, http))
            .pipe(fx.scope.provide(scope))
        )
        exporter.push({"value": 1})
        yield from scope.close(fx.Success(None))
        assert len(seen.requests) == 1
        yield from flusher.flush
        assert len(seen.requests) == 1

    yield from program.pipe(layer.provide(otlp_exporter.layer_flusher))


@testing.effect
def test_succeeds_with_no_registered_exporters():
    """flush succeeds with no registered exporters"""

    @fx.gen
    def program():
        flusher = yield from otlp_exporter.Flusher()
        yield from flusher.flush

    yield from program.pipe(layer.provide(otlp_exporter.layer_flusher))


@testing.effect
def test_is_available_when_the_sdk_is_disabled():
    """flush is available when the SDK is disabled"""
    seen, http = with_status(200)
    provider = config_provider.from_env({"OTEL_SDK_DISABLED": "true"})
    signals = (
        otlp_tracer.layer_from_config()
        .pipe(layer.provide(otlp_serialization.layer_json))
        .pipe(layer.provide_merge(client_layer(http)))
        .pipe(layer.provide_merge(config_provider.layer(provider)))
    )

    @fx.gen
    def program():
        flusher = yield from otlp_exporter.Flusher()
        yield from flusher.flush

    yield from program.pipe(layer.provide(signals))
    assert seen.requests == []


@testing.effect
def test_does_not_fail_when_the_collector_returns_500():
    """flush does not fail when the collector returns 500"""
    seen, http = with_status(500)

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        fiber = yield from flusher.flush.fork()
        yield from _yield_now_n(3)
        yield from testing.adjust("3 seconds")
        yield from fiber.join()
        assert len(seen.requests) == 4
        yield from flusher.flush
        assert len(seen.requests) == 4

    yield from _with_flusher(program, http)


@testing.effect
def test_drains_what_came_before_it_in_any_order_of_completion_without_cancelling():
    """flush drains in-flight and pre-flush items across out-of-order completion without cancelling"""  # noqa: E501
    http, interrupted, releases, started = yield from _controlled_client(4)
    batches: list[list[int]] = []

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(2, _values(batches), concurrency=2)
        flusher = yield from otlp_exporter.Flusher()

        # [1, 2] and [3, 4] are in flight, [5, 6] is queued.
        exporter.push({"value": 1})
        exporter.push({"value": 2})
        yield from started[0].wait()
        exporter.push({"value": 3})
        exporter.push({"value": 4})
        yield from started[1].wait()
        exporter.push({"value": 5})
        exporter.push({"value": 6})

        # A flush that is interrupted cancels no export and drops nothing queued.
        timed_out = yield from flusher.flush.timeout_option("10 millis").fork()
        yield from testing.adjust("10 millis")
        assert (yield from timed_out.join()) is None
        assert (yield from interrupted.get()) == 0

        # This flush is for 1 to 6; 7 and 8 come after it.
        flush_fiber = yield from flusher.flush.fork()
        yield from _yield_now_n(2)
        assert flush_fiber.poll_unsafe() is None
        exporter.push({"value": 7})
        exporter.push({"value": 8})

        yield from releases[1].succeed(None)
        yield from started[2].wait()
        assert flush_fiber.poll_unsafe() is None
        yield from releases[2].succeed(None)
        yield from started[3].wait()
        assert flush_fiber.poll_unsafe() is None

        # [1, 2] was the last of them: the flush does not wait for [7, 8].
        yield from releases[0].succeed(None)
        yield from flush_fiber.join()
        assert batches == [[1, 2], [3, 4], [5, 6], [7, 8]]
        yield from releases[3].succeed(None)

    yield from _with_flusher(program, http)


@testing.effect
def test_drains_pushed_items_and_still_exports_empty_snapshots():
    """flush drains pushed items and still exports empty snapshots when exportEmpty is enabled"""
    _, http = with_status(200)
    payloads: list[list[int]] = []
    dropped: list[int] = []

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(
            "disabled",
            _values(payloads),
            max_queue_size=2,
            on_drop=dropped.append,
            export_empty=True,
        )
        flusher = yield from otlp_exporter.Flusher()
        for value in (1, 2, 3):
            exporter.push({"value": value})
            yield from flusher.flush

    yield from _with_flusher(program, http)
    assert dropped == []
    assert payloads == [[1], [2], [3], []]


@testing.effect
def test_a_failed_export_disables_the_exporter_for_60_seconds():
    """Not an Effect title: pins Effect's 60-second window (``disabledUntil``),
    which its tests leave unchecked. Items pushed inside it are dropped."""
    seen, http = with_status(400)

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        yield from flusher.flush
        yield from testing.adjust("59 seconds")
        yield from flusher.flush
        exporter.push({"value": 2})
        yield from flusher.flush
        assert len(seen.requests) == 1

        yield from testing.adjust("1 second")
        yield from flusher.flush
        exporter.push({"value": 3})
        yield from flusher.flush
        assert len(seen.requests) == 2

    yield from _with_flusher(program, http)


@testing.effect
def test_the_export_interval_starts_with_the_first_push():
    """Not an Effect 4.0.6 title: Effect 4.1.2's ``make`` arms the interval with
    the first push, so an item pushed at 2 seconds goes out at 7, not 5."""
    times: list[int] = []

    def answer(request: HttpClientRequest) -> HttpClientResponse:
        return response.make(request)

    seen, http = collector(answer)

    @fx.gen
    def program():
        exporter = yield from _make_exporter(
            http, export_interval="5 seconds", max_batch_size="disabled"
        )
        yield from testing.adjust("2 seconds")
        exporter.push({"value": 1})
        yield from testing.adjust("4900 millis")
        times.append(len(seen.requests))
        yield from testing.adjust("100 millis")
        times.append(len(seen.requests))

    yield from fx.scoped(program)
    assert times == [0, 1]


@testing.effect
def test_an_exporter_that_emptied_its_buffer_rearms_on_the_next_push():
    """Not an Effect 4.0.6 title: Effect 4.1.2 disarms the interval once an
    export empties the buffer; the next push starts a fresh interval."""
    seen, http = collector()

    @fx.gen
    def program():
        exporter = yield from _make_exporter(
            http, export_interval="5 seconds", max_batch_size="disabled"
        )
        exporter.push({"value": 1})
        yield from testing.adjust("5 seconds")
        assert len(seen.requests) == 1
        yield from testing.adjust("3 seconds")
        exporter.push({"value": 2})
        yield from testing.adjust("4 seconds")
        assert len(seen.requests) == 1
        yield from testing.adjust("1 second")
        assert len(seen.requests) == 2

    yield from fx.scoped(program)


@testing.effect
def test_a_push_after_the_disabled_window_ends_it():
    """Not an Effect 4.0.6 title: in Effect 4.1.2 ``push`` ends a disabled window
    that has run out, so an item pushed after the minute is exported."""
    statuses = [400]

    def answer(request: HttpClientRequest) -> HttpClientResponse:
        return response.make(request, status=statuses.pop() if statuses else 200)

    seen, http = collector(answer)

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10)
        flusher = yield from otlp_exporter.Flusher()
        exporter.push({"value": 1})
        yield from flusher.flush
        yield from testing.adjust("60 seconds")
        exporter.push({"value": 2})
        yield from flusher.flush
        assert len(seen.requests) == 2

    yield from _with_flusher(program, http)


_STRATEGIES: tuple[Strategy, ...] = ("sequential", "parallel")


def _recording_flusher(events: list[str]) -> otlp_exporter.FlusherService:
    """Records when the exporter registers and when its registration is removed."""

    def register(run: fx.Effect[None]) -> fx.Effect[None, Never, Scope]:
        return fx.sync(lambda: events.append("registered")).and_then(
            fx.scope.add_finalizer(lambda _: fx.sync(lambda: events.append("unregistered")))
        )

    return otlp_exporter.FlusherService(flush=fx.void, register=register)


@pytest.mark.parametrize("strategy", _STRATEGIES)
@pytest.mark.parametrize("interval", ["1 hour", duration.infinity], ids=["finite", "infinite"])
@testing.effect
def test_the_exporter_is_one_finalizer_of_its_scope(strategy: Strategy, interval: DurationInput):
    """Not an Effect title: the exports, shutdown, timer and flusher registration close as one
    sequential group, whatever the scope's strategy."""
    scope = CloseableScope(strategy)
    http, _, _, _ = yield from _controlled_client(0)
    events: list[str] = []
    exporter = _make_exporter_raw(10, None, interval).pipe(fx.provide_service(HttpClient, http))
    yield from exporter.pipe(
        fx.provide_service(otlp_exporter.Flusher, _recording_flusher(events))
    ).pipe(fx.scope.provide(scope))
    assert scope.finalizer_count == 1
    assert events == ["registered"]

    yield from scope.close(fx.Success(None))
    assert scope.finalizer_count == 0
    assert events == ["registered", "unregistered"]


@pytest.mark.parametrize("strategy", _STRATEGIES)
@testing.effect
def test_an_exporter_made_in_a_closed_scope_leaves_nothing_behind(strategy: Strategy):
    """Not an Effect title: its finalizers run as they are added."""
    scope = CloseableScope(strategy)
    yield from scope.close(fx.Success(None))
    http, _, _, _ = yield from _controlled_client(0)
    events: list[str] = []
    exporter = _make_exporter_raw(10).pipe(fx.provide_service(HttpClient, http))
    yield from exporter.pipe(
        fx.provide_service(otlp_exporter.Flusher, _recording_flusher(events))
    ).pipe(fx.scope.provide(scope))
    assert scope.finalizer_count == 0
    assert events == ["registered", "unregistered"]


@pytest.mark.parametrize("strategy", _STRATEGIES)
@testing.effect
def test_shutdown_stops_the_timer_before_the_final_export(strategy: Strategy):
    """Not an Effect title: in a sequential scope the exporter also closes between the
    finalizers added after it and those added before it."""
    scope = CloseableScope(strategy)
    http, interrupted, releases, started = yield from _controlled_client(2)
    events: list[str] = []

    def note(event: str) -> fx.Effect[None]:
        return scope.add_finalizer(lambda _: fx.sync(lambda: events.append(event)))

    def body(items: list[Any]) -> tuple[HttpBody, fx.Effect[None]]:
        events.append("export")
        return http_body.EMPTY, fx.sync(lambda: events.append("exported"))

    yield from note("before")
    yield from (
        otlp_exporter.make(
            label="OtlpExporterTest",
            url="http://localhost:4318/v1/metrics",
            headers=None,
            export_interval="1 second",
            max_batch_size="disabled",
            body=body,
            shutdown_timeout="10 seconds",
            export_empty=True,
        )
        .pipe(fx.provide_service(HttpClient, http))
        .pipe(fx.provide_service(otlp_exporter.Flusher, _recording_flusher(events)))
        .pipe(fx.scope.provide(scope))
    )
    yield from note("after")

    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from started[0].wait()
    # A timer still running would export each second, even with nothing buffered.
    yield from testing.adjust("5 seconds")
    assert not (yield from started[1].is_done())
    assert close_fiber.poll_unsafe() is None
    yield from releases[0].succeed(None)
    yield from close_fiber.join()

    assert (yield from interrupted.get()) == 0
    exporter_events = [event for event in events if event not in ("before", "after")]
    assert exporter_events == ["registered", "unregistered", "export", "exported"]
    if strategy == "sequential":
        assert events == ["registered", "after", "unregistered", "export", "exported", "before"]


@testing.effect
def test_parallel_shutdown_waits_for_its_exports_beside_other_finalizers():
    """Not an Effect title: the scope's other finalizers don't wait for the exporter, and the
    timeout still interrupts an export that does not finish."""
    scope = CloseableScope("parallel")
    http, interrupted, _, started = yield from _controlled_client(1)
    others: list[str] = []
    yield from scope.add_finalizer(lambda _: fx.sync(lambda: others.append("before")))
    exporter = yield from _make_exporter(http).pipe(fx.scope.provide(scope))
    yield from scope.add_finalizer(lambda _: fx.sync(lambda: others.append("after")))
    exporter.push({"value": 1})
    yield from started[0].wait()

    close_fiber = yield from scope.close(fx.Success(None)).fork()
    yield from testing.adjust("999 millis")
    assert sorted(others) == ["after", "before"]
    assert close_fiber.poll_unsafe() is None
    assert (yield from interrupted.get()) == 0

    yield from testing.adjust("1 millis")
    yield from close_fiber.join()
    assert (yield from interrupted.get()) == 1


@pytest.mark.parametrize("strategy", _STRATEGIES)
@testing.effect
def test_the_client_body_and_logger_run_in_the_callers_scope(strategy: Strategy):
    """Not an Effect title: on a full batch, on the interval and at shutdown, so what the client
    adds to its scope is released with the caller's."""
    scope = CloseableScope(strategy)
    ran_in: list[tuple[str, CloseableScope | None]] = []
    released: list[int] = []
    statuses = [200, 200, 400]

    def saw(part: str) -> fx.Effect[Any, Any, Any]:
        return Scope().map(lambda current: ran_in.append((part, current)))

    def post(requests: fx.Effect[HttpClientRequest, Any, Any]) -> fx.Effect[Any, Any, Any]:
        @fx.gen
        def send():
            request = yield from requests
            yield from saw("client")
            status = statuses.pop(0)
            number = 3 - len(statuses)
            yield from fx.scope.add_finalizer(lambda _: fx.sync(lambda: released.append(number)))
            return response.make(request, status=status)

        return send

    def log(options: Options) -> None:
        if options.log_level == LogLevel.WARN:
            context = options.fiber._context  # pyright: ignore[reportPrivateUsage]
            ran_in.append(("logger", context.get_or_none(Scope)))

    exporter = yield from (
        otlp_exporter.make(
            label="OtlpExporterTest",
            url="http://localhost:4318/v1/logs",
            headers=None,
            export_interval="1 second",
            max_batch_size=2,
            body=lambda _: (http_body.EMPTY, saw("body")),
            shutdown_timeout="1 second",
        )
        .pipe(fx.provide_service(HttpClient, client.make_with(post, fx.succeed)))
        .pipe(layer.provide(otlp_exporter.layer_flusher))
        .pipe(fx.provide(logger.layer([Logger.make(log)])))
        .pipe(fx.scope.provide(scope))
    )
    exporter.push({"value": 1})
    exporter.push({"value": 2})
    yield from _yield_now_n(3)
    exporter.push({"value": 3})
    yield from testing.adjust("1 second")
    assert statuses == [400]
    assert scope.finalizer_count == 3
    assert released == []

    exporter.push({"value": 4})
    yield from scope.close(fx.Success(None))
    assert sorted(released) == [1, 2, 3]
    assert [part for part, _ in ran_in] == ["client", "body", "client", "body", "client", "logger"]
    assert all(current is scope for _, current in ran_in)


@pytest.mark.parametrize(
    ("waited", "warned", "left"),
    [("59999 millis", 1, "1 millis"), ("60 seconds", 2, "60 seconds")],
    ids=["live", "expired"],
)
@testing.effect
def test_a_late_failure_starts_a_new_cooldown_only_once_the_last_has_expired(
    waited: str, warned: int, left: str
):
    """Not an Effect title: an export in flight since before the cooldown fails ``waited`` after
    it started. During it, the cooldown neither restarts nor warns again; once it has expired, a
    new one starts with a warning, even with no push or export in between."""
    scope = CloseableScope()
    release = yield from fx.Deferred[None].make()
    attempts = 0
    warnings: list[Options] = []

    def post(
        requests: fx.Effect[HttpClientRequest, Any, Any],
    ) -> fx.Effect[HttpClientResponse, HttpClientError]:
        @fx.gen
        def send():
            nonlocal attempts
            request = yield from requests
            attempts += 1
            if attempts == 1:
                yield from release.wait()
            return response.make(request, status=400 if attempts <= 2 else 200)

        return send

    def log(options: Options) -> None:
        if options.log_level == LogLevel.WARN:
            warnings.append(options)

    exporter = yield from (
        _make_exporter(client.make_with(post, fx.succeed))
        .pipe(fx.provide(logger.layer([Logger.make(log)])))
        .pipe(fx.scope.provide(scope))
    )
    exporter.push({"value": 1})
    exporter.push({"value": 2})
    yield from _yield_now_n(3)
    assert (attempts, len(warnings)) == (2, 1)

    yield from testing.adjust(waited)
    yield from release.succeed(None)
    yield from _yield_now_n(3)
    assert (attempts, len(warnings)) == (2, warned)

    # Dropped until the cooldown ends, to the millisecond.
    before_end = duration.from_input_unsafe(left).subtract(duration.millis(1))
    yield from testing.adjust(before_end)
    exporter.push({"value": 3})
    yield from _yield_now_n(3)
    assert attempts == 2

    yield from testing.adjust("1 millis")
    exporter.push({"value": 4})
    yield from _yield_now_n(3)
    assert (attempts, len(warnings)) == (3, warned)
    yield from scope.close(fx.Success(None))
    assert attempts == 3


@dataclass
class _HeldClock:
    """A clock set by hand, counting its reads. ``held`` runs once, inside a read on the
    thread named ``hold``, after that read has its time."""

    millis: int = 0
    reads: int = 0
    hold: str | None = None
    held: Callable[[], None] = lambda: None

    def current_time_millis_unsafe(self) -> float:
        return self.millis

    def monotonic_unsafe(self) -> float:
        return self.millis / 1000

    def now_nanos_unsafe(self) -> int:
        now = self.millis * 1_000_000
        self.reads += 1
        if threading.current_thread().name == self.hold:
            self.hold = None
            self.held()
        return now

    def monotonic_nanos_unsafe(self) -> int:
        return self.millis * 1_000_000

    def sleep(self, duration: Duration) -> fx.Effect[None]:
        return fx.never


def _push_held_at_the_pause_end(
    clock: _HeldClock, exporter: otlp_exporter.Exporter, item: Any, meanwhile: Callable[[], None]
) -> list[BaseException]:
    """Push ``item`` on another thread, running ``meanwhile`` on this one while that push is
    held in its clock read; what the push raised."""
    reading, resume = threading.Event(), threading.Event()
    raised: list[BaseException] = []

    def held() -> None:
        reading.set()
        assert resume.wait(HANG_SECONDS)

    def push() -> None:
        try:
            exporter.push(item)
        except BaseException as error:
            raised.append(error)

    clock.hold, clock.held = "held-push", held
    thread = threading.Thread(target=push, name="held-push", daemon=True)
    thread.start()
    try:
        assert reading.wait(HANG_SECONDS)
        meanwhile()
    finally:
        resume.set()
        thread.join(HANG_SECONDS)
    assert not thread.is_alive()
    return raised


@contextmanager
def _held_clock_exporter(
    *statuses: int, max_batch_size: int = 10, body: Callable[[list[Any]], None] = lambda _: None
) -> Generator[tuple[_HeldClock, otlp_exporter.Exporter, Callable[[], None]]]:
    """A clock, an exporter with no timer whose posts are answered with ``statuses`` and then
    200, and its flush. Each flush is a run of its own, on the thread that calls it."""
    clock, scope, answers = _HeldClock(), CloseableScope(), list(statuses)
    _, http = collector(
        lambda request: response.make(request, status=answers.pop(0) if answers else 200)
    )

    def payload(items: list[Any]) -> HttpBody:
        body(items)
        return http_body.EMPTY

    @fx.gen
    def build():
        exporter = yield from _make_exporter_raw(max_batch_size, payload, duration.infinity)
        return exporter, (yield from otlp_exporter.Flusher())

    exporter, flusher = fx.run_blocking(
        build.pipe(fx.provide_service(HttpClient, http))
        .pipe(layer.provide(otlp_exporter.layer_flusher))
        .pipe(fx.provide_service(Clock, clock))
        .pipe(fx.scope.provide(scope))
    )
    try:
        yield clock, exporter, lambda: fx.run_blocking(flusher.flush)
    finally:
        fx.run_blocking(scope.close(fx.Success(None)))


def test_two_threads_can_push_as_a_pause_ends():
    """Not an Effect title: JavaScript has one thread. Another thread's push ends the pause
    while a push is reading the clock; neither raises, and both items are sent."""
    sent: list[Any] = []
    with _held_clock_exporter(400, body=sent.extend) as (clock, exporter, flush):
        exporter.push("failed")
        flush()
        clock.millis = 60_000
        raised = _push_held_at_the_pause_end(
            clock, exporter, "held", lambda: exporter.push("meanwhile")
        )
        assert raised == []
        flush()
    assert sent == ["failed", "meanwhile", "held"]


def test_a_push_that_saw_a_pause_end_leaves_a_newer_one_on():
    """Not an Effect title: while a push reads the clock at the end of a pause, another thread's
    failed export starts a new pause. The held push may keep its item, as it overlaps that
    start, but a push after it is dropped until the new pause ends."""
    sent: list[Any] = []
    with _held_clock_exporter(400, 400, body=sent.extend) as (clock, exporter, flush):
        exporter.push("first failed")
        flush()
        clock.millis = 60_000

        def fail_again() -> None:
            exporter.push("second failed")
            flush()

        assert _push_held_at_the_pause_end(clock, exporter, "held", fail_again) == []
        assert sent == ["first failed", "second failed"]
        clock.millis = 119_999
        exporter.push("dropped")
        clock.millis = 120_000
        exporter.push("kept")
        flush()
    assert "dropped" not in sent
    assert sent[-1] == "kept"


def test_an_ended_pause_stays_ended_when_the_clock_goes_back():
    """Not an Effect title: the first push at the end of a pause ends it for good."""
    sent: list[Any] = []
    with _held_clock_exporter(400, body=sent.extend) as (clock, exporter, flush):
        exporter.push("failed")
        flush()
        clock.millis = 60_000
        exporter.push("ends it")
        clock.millis = 0
        exporter.push("clock went back")
        flush()
    assert sent == ["failed", "ends it", "clock went back"]


def test_a_push_reads_the_clock_only_while_a_pause_is_on():
    """Not an Effect title: once for each push until one finds that the pause has run out."""
    with _held_clock_exporter(400) as (clock, exporter, flush):

        def reads() -> int:
            before = clock.reads
            exporter.push("item")
            return clock.reads - before

        assert [reads(), reads()] == [0, 0]
        flush()
        assert [reads(), reads()] == [1, 1]
        clock.millis = 60_000
        assert [reads(), reads()] == [1, 0]


@testing.effect
def test_items_pushed_while_a_batch_is_encoded_wait_for_the_next():
    """Not an Effect title: ``body`` pushes again on its own thread, enough to fill a batch.
    Each item is sent once, in order, and no request is empty."""
    _, http = with_status(200)
    batches: list[list[int]] = []
    more = [3, 4, 5]

    @fx.gen
    def program():
        def encode(items: list[Any]) -> HttpBody:
            batches.append(list(items))
            pushed, more[:] = list(more), []
            for item in pushed:
                exporter.push(item)
            return http_body.EMPTY

        exporter = yield from _make_exporter_raw(2, encode)
        exporter.push(1)
        exporter.push(2)
        yield from (yield from otlp_exporter.Flusher()).flush

    yield from _with_flusher(program, http)
    assert batches == [[1, 2], [3, 4], [5]]


def test_an_item_whose_destructor_pushes_is_sent_and_so_is_what_it_pushed():
    """Not an Effect title: an exporter frees each item after its export or, when a pause
    drops it, as the pause starts. A push from its destructor is like any other."""
    sent: list[str] = []
    freed: list[str] = []

    class Item:
        def __init__(self, name: str) -> None:
            self.name = name

        def __del__(self) -> None:
            freed.append(self.name)
            exporter.push(f"from {self.name}")

    def encode(items: list[Any]) -> None:
        sent.extend(item if isinstance(item, str) else item.name for item in items)
        if len(sent) == 2:
            # Waits in the buffer when this export fails, so the pause drops it.
            exporter.push(Item("dropped"))

    with _held_clock_exporter(200, 400, body=encode) as (clock, exporter, flush):
        exporter.push(Item("exported"))
        flush()
        gc.collect()
        assert (sent, freed) == (["exported"], ["exported"])
        flush()
        gc.collect()
        assert sent == ["exported", "from exported"]
        assert freed == ["exported", "dropped"]
        clock.millis = 60_000
        exporter.push("after")
        flush()
    assert sent == ["exported", "from exported", "after"]


def _batches_to(sent: list[list[Any]]) -> Callable[[list[Any]], HttpBody]:
    def body(items: list[Any]) -> HttpBody:
        sent.append(items)
        return http_body.EMPTY

    return body


def _latch_opened_by_pushing(exporter: otlp_exporter.Exporter, item: Any) -> Latch:
    """Push ``item``; the latch that starts the interval. ``push`` is plain code, so nothing
    else has run when the first latch opens: that opening is the push's own."""
    opened: list[Latch] = []
    real = Latch.open_unsafe

    def open_unsafe(self: Latch) -> bool:
        opened.append(self)
        return real(self)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Latch, "open_unsafe", open_unsafe)
        exporter.push(item)
    return opened[0]


@contextmanager
def _just_before_closing(latch: Latch, act: Callable[[], None]) -> Generator[None]:
    """Run ``act`` once, as the block first closes ``latch``, just before it closes: where
    another thread's push can land. Fails if the block never closes it."""
    acted = 0
    real = Latch.close_unsafe

    def close_unsafe(self: Latch) -> bool:
        nonlocal acted
        if self is latch and not acted:
            acted += 1
            act()
        return real(self)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Latch, "close_unsafe", close_unsafe)
        yield
    assert acted == 1


@testing.effect
def test_an_item_pushed_as_the_timer_stops_is_sent_an_interval_later():
    """Not an Effect title: the timer's export has emptied the buffer, and another thread's push
    lands just before the timer stops. Nothing else is pushed, flushed or closed."""
    sent: list[list[Any]] = []
    _, http = collector()

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10, _batches_to(sent), "5 seconds")
        latch = _latch_opened_by_pushing(exporter, "A")

        def push() -> None:
            assert sent == [["A"]]
            exporter.push("X")

        with _just_before_closing(latch, push):
            yield from testing.adjust("5 seconds")
        yield from testing.adjust("4999 millis")
        assert sent == [["A"]]
        yield from testing.adjust("1 millis")
        assert sent == [["A"], ["X"]]

    yield from _with_flusher(program, http)


@testing.effect
def test_an_item_pushed_as_a_flush_stops_the_timer_is_sent_when_its_interval_ends():
    """Not an Effect title: a flush 2 seconds into the interval has emptied the buffer, and
    another thread's push lands just before the flush stops the timer. The item goes out when
    the interval ends, not before."""
    sent: list[list[Any]] = []
    _, http = collector()

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10, _batches_to(sent), "5 seconds")
        flusher = yield from otlp_exporter.Flusher()
        latch = _latch_opened_by_pushing(exporter, "A")
        yield from testing.adjust("2 seconds")

        def push() -> None:
            assert sent == [["A"]]
            exporter.push("X")

        with _just_before_closing(latch, push):
            yield from flusher.flush
        yield from testing.adjust("2999 millis")
        assert sent == [["A"]]
        yield from testing.adjust("1 millis")
        assert sent == [["A"], ["X"]]

    yield from _with_flusher(program, http)


@testing.effect
def test_a_push_buffers_its_item_before_it_starts_the_timer():
    """Not an Effect title: another thread's flush lands just after a push has started the
    timer. Nothing else is pushed, flushed or closed, and the item is sent."""
    sent: list[list[Any]] = []
    _, http = collector()

    @fx.gen
    def program():
        exporter = yield from _make_exporter_raw(10, _batches_to(sent), "5 seconds")
        flusher = yield from otlp_exporter.Flusher()
        latch = _latch_opened_by_pushing(exporter, "A")
        yield from testing.adjust("5 seconds")
        assert sent == [["A"]]

        flushes = 0
        real = Latch.open_unsafe

        def open_unsafe(self: Latch) -> bool:
            nonlocal flushes
            opened = real(self)
            if self is latch and not flushes:
                flushes += 1
                fx.run_sync(flusher.flush)
            return opened

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(Latch, "open_unsafe", open_unsafe)
            exporter.push("X")
        assert flushes == 1
        yield from testing.adjust("5 seconds")
        assert sent == [["A"], ["X"]]

    yield from _with_flusher(program, http)


def test_a_destructor_run_amid_any_change_can_push():
    """Not an Effect title: the garbage collector runs at almost every allocation here, so it
    also frees cycles whose destructors push while the exporter takes a batch or counts one as
    sent. Nothing waits for itself, and each item is sent once."""
    sent: list[Any] = []
    rounds = 200

    class Cycle:
        def __init__(self, name: int) -> None:
            self.name = name
            self.me = self

        def __del__(self) -> None:
            exporter.push(-self.name)

    def work() -> None:
        for name in range(1, rounds + 1):
            Cycle(name)
            exporter.push(name)
            if name % 3 == 0:
                flush()

    with _held_clock_exporter(max_batch_size=4, body=sent.extend) as (_, exporter, flush):
        before = gc.get_threshold()
        thread = threading.Thread(target=work, daemon=True)
        gc.set_threshold(1, 1_000_000)
        try:
            thread.start()
            thread.join(HANG_SECONDS)
        finally:
            gc.set_threshold(*before)
        assert not thread.is_alive()
        gc.collect()
        flush()
    assert sorted(sent) == [*range(-rounds, 0), *range(1, rounds + 1)]


def test_a_flush_waits_for_a_batch_another_run_is_sending():
    """Not an Effect title: JavaScript has one run. The run that made the exporter has returned,
    so the full batch is sent in the background; a flush elsewhere waits for it, and one that
    gives up leaves it to finish."""
    scope = CloseableScope()
    reached = threading.Event()
    release = fx.run_sync(fx.Deferred[None].make())
    answered: list[int] = []

    def post(
        requests: fx.Effect[HttpClientRequest, Any, Any],
    ) -> fx.Effect[HttpClientResponse, HttpClientError]:
        @fx.gen
        def send():
            request = yield from requests
            reached.set()
            yield from release.wait()
            answered.append(1)
            return response.make(request)

        return send

    exporter, flusher = fx.run_blocking(_outside(client.make_with(post, fx.succeed), scope))
    exporter.push("item")
    assert reached.wait(HANG_SECONDS)
    gave_up = fx.run_blocking(flusher.flush.timeout_option("20 millis"))
    assert gave_up is None
    assert answered == []

    fx.run_sync(release.succeed(None))
    fx.run_blocking(flusher.flush)
    assert answered == [1]
    fx.run_blocking(scope.close(fx.Success(None)))


def test_a_batch_in_flight_on_a_loop_that_closed_holds_nothing_up():
    """Not an Effect title: the exporter was made on an asyncio loop that has closed, with the
    one export it allows in flight. Its fiber can never end. A later push does not raise, and a
    flush elsewhere sends what is queued."""
    scope = CloseableScope()
    sent: list[list[Any]] = []
    answers: list[fx.Effect[None]] = [fx.never]

    def post(
        requests: fx.Effect[HttpClientRequest, Any, Any],
    ) -> fx.Effect[HttpClientResponse, HttpClientError]:
        return requests.tap(lambda _: answers.pop() if answers else fx.void).map(response.make)

    async def main() -> tuple[otlp_exporter.Exporter, otlp_exporter.FlusherService]:
        built = _outside(client.make_with(post, fx.succeed), scope, _batches_to(sent))
        exporter, flusher = await fx.run_async(built)
        exporter.push("lost with the loop")
        while not sent:
            await asyncio.sleep(0)
        return exporter, flusher

    exporter, flusher = asyncio.run(main())
    exporter.push("queued")
    flushed = fx.run_blocking(flusher.flush.timeout_option(duration.seconds(HANG_SECONDS)))
    assert flushed is not None
    assert sent == [["lost with the loop"], ["queued"]]
    fx.run_blocking(scope.close(fx.Success(None)))


def _outside(
    http: Client, scope: CloseableScope, body: Callable[[list[Any]], HttpBody] | None = None
) -> fx.Effect[tuple[otlp_exporter.Exporter, otlp_exporter.FlusherService]]:
    """An exporter in ``scope`` that sends one item at a time, and its flusher: both outlive
    the run that makes them."""

    @fx.gen
    def build():
        exporter = yield from _make_exporter_raw(1, body, duration.infinity, concurrency=1)
        return exporter, (yield from otlp_exporter.Flusher())

    return (
        build.pipe(fx.provide_service(HttpClient, http))
        .pipe(layer.provide(otlp_exporter.layer_flusher))
        .pipe(fx.scope.provide(scope))
    )
