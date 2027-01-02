"""The batch exporter every OTLP signal posts through (Effect's
``OtlpExporter``): it queues encoded telemetry, posts batches on an
interval or when one is full, a limited number at a time, retries transient
failures, stops exporting for 60 seconds after one it cannot handle, and
flushes when its scope closes.

``Flusher`` drains every exporter sharing it on demand; the signal layers
share ``layer_flusher``, so one ``flush`` drains traces, logs and metrics.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal, Never, Self

from pyfect import byte_size
from pyfect import layer as _layer
from pyfect._concurrency import _resolve_concurrency, for_each
from pyfect._core import _WithFiber
from pyfect._effect_args import require_effect
from pyfect._fiber_collections import CapturedRuntime
from pyfect._service_copy import replaced
from pyfect._version import VERSION
from pyfect.clock import Clock, now_millis_unsafe
from pyfect.context import Tag
from pyfect.duration import Input as DurationInput
from pyfect.duration import from_input_unsafe, zero
from pyfect.effect import Effect, gen, provide_service, succeed, suspend, sync
from pyfect.http import headers as _headers
from pyfect.http import request as _request
from pyfect.http.body import HttpBody
from pyfect.http.client import (
    HttpClient,
    HttpClientError,
    HttpClientService,
    TracerPropagationEnabled,
    transform_response,
)
from pyfect.http.error import StatusCodeError
from pyfect.http.headers import parse_retry_after, retry_after_delay
from pyfect.http.request import HttpClientRequest
from pyfect.http.response import HttpClientResponse, with_body_limit
from pyfect.latch import Latch
from pyfect.layer import Layer
from pyfect.observability._otlp_batches import Batches, ExportTimer, flush_every
from pyfect.observability._otlp_workers import Workers
from pyfect.result import Ok
from pyfect.schedule import Metadata, forever
from pyfect.scope import Scope, add_finalizer, provide

__all__ = [
    "Compression",
    "Exporter",
    "Flusher",
    "FlusherService",
    "layer_flusher",
    "make",
]

type Compression = Literal["gzip", "none"]
"""Request compression; ``"gzip"`` leaves bodies under 1 KB as they are."""


class FlusherService:
    """``flush`` drains every registered exporter at once; ``register``
    adds an export until the current scope closes."""

    __slots__ = ("_flush", "_register")

    def __replace__(self, **changes: Any) -> Self:
        """A copy with ``changes`` to the constructor's arguments (``copy.replace``)."""
        return replaced(self, changes)

    def __init__(
        self,
        *,
        flush: Effect[None],
        register: Callable[[Effect[None]], Effect[None, Never, Scope]],
    ) -> None:
        self._flush = flush
        self._register = register

    @property
    def flush(self) -> Effect[None]:
        """Sends, from every registered exporter at once, what it accepted before
        the call, and waits for that and for the exports already in flight; items
        pushed meanwhile may join a batch, but it does not wait for them. Never
        fails. An exporter in its 60-second disabled window starts nothing.
        Interrupting it only ends the wait. There is no built-in timeout, so
        bound it with ``timeout_option``. A no-op when nothing is registered."""
        return self._flush

    def register(self, run: Effect[None]) -> Effect[None, Never, Scope]:
        """Adds ``run`` (an exporter's export-now) to the registry until
        the current scope closes, when it is removed. Never fails."""
        require_effect(run, "run")
        return self._register(run)


class Flusher(Tag[FlusherService]):
    """The registry of exporter flushes."""


def _make_flusher() -> FlusherService:
    registry: dict[int, Effect[None]] = {}

    def flush() -> Effect[None]:
        if not registry:
            return succeed(None)
        return for_each(list(registry.values()), lambda run: run, concurrency="unbounded").as_void()

    def register(run: Effect[None]) -> Effect[None, Never, Scope]:
        def add() -> None:
            registry[id(run)] = run

        return sync(add).and_then(
            add_finalizer(lambda _exit: sync(lambda: registry.pop(id(run), None)))
        )

    return FlusherService(flush=suspend(flush), register=register)


layer_flusher: Final[Layer[Flusher]] = _layer.sync(Flusher, _make_flusher)
"""A ``Flusher`` with a fresh registry. One constant, so every signal layer
that uses it shares one registry per layer build (layers are memoized by
identity). Flushing an empty registry does nothing."""


def _retry_after_delay(value: str | None) -> Effect[DurationInput]:
    """A valid ``Retry-After``'s delay; a missing or invalid one waits 5
    seconds."""
    retry_after = None if value is None else parse_retry_after(value)
    if not isinstance(retry_after, Ok):
        return succeed("5 seconds")
    parsed = retry_after.value
    return Clock().map(lambda clock: retry_after_delay(parsed, now_millis_unsafe(clock)))


def _delay(meta: Metadata[object, object]) -> Effect[DurationInput]:
    error = meta.output
    if (
        isinstance(error, HttpClientError)
        and isinstance(error.reason, StatusCodeError)
        and error.reason.response.status == 429
    ):
        return _retry_after_delay(error.reason.response.headers.get("retry-after"))
    return succeed("1 second")


_POLICY: Final = forever.passthrough().add_delay(_delay)
"""Retry with a second's pause, or a 429's ``Retry-After``."""


@dataclass(frozen=True, slots=True)
class Exporter:
    """``push`` queues one item for the next batch (dropped while the exporter
    is disabled or its queue is full)."""

    push: Callable[[Any], None]


_MAX_RESPONSE_SIZE: Final = byte_size.kibibytes(64)


def _drain(response: HttpClientResponse) -> Effect[None]:
    """Read the body, which releases the connection, or end it at the size limit."""
    return with_body_limit(response, _MAX_RESPONSE_SIZE).bytes_.ignore_cause()


def _drain_error(error: HttpClientError) -> Effect[None]:
    response = error.response
    return succeed(None) if response is None else _drain(response)


def _client(http: HttpClientService[HttpClientError]) -> HttpClientService[HttpClientError]:
    return (
        http.filter_status_ok()
        .tap_error(_drain_error)
        .pipe(transform_response(provide_service(TracerPropagationEnabled, False)))
        .retry_transient(schedule=_POLICY, times=3)
    )


def _post(url: str, headers: _headers.Input | None, label: str) -> HttpClientRequest:
    exporter_agent = f"OTel-OTLP-Exporter-Python-Pyfect-{label}/{VERSION}"
    user_headers = _headers.from_input(headers)
    user_agent = user_headers.get("user-agent")
    return _request.post(
        url,
        headers=user_headers.set(
            "user-agent", f"{user_agent} {exporter_agent}" if user_agent else exporter_agent
        ),
    )


def make(
    *,
    url: str,
    headers: _headers.Input | None,
    label: str,
    export_interval: DurationInput,
    max_batch_size: int | Literal["disabled"],
    body: Callable[[list[Any]], tuple[HttpBody, Effect[None]]],
    shutdown_timeout: DurationInput,
    max_queue_size: int | None = None,
    concurrency: int | Literal["unbounded"] = 4,
    on_drop: Callable[[int], object] | None = None,
    compression: Compression = "none",
    export_empty: bool = False,
) -> Effect[Exporter, Never, Flusher | HttpClient | Scope]:
    """A scoped batch exporter posting ``body(items)`` to ``url``.

    It exports ``export_interval`` after the first item is queued (each
    export finishing before the next interval starts) and as soon as
    ``max_batch_size`` items are queued; with ``max_batch_size="disabled"``
    only on the interval or a flush. Batches go out in the order their items
    came, at most ``concurrency`` at a time, retries included. At most
    ``max_queue_size`` items (2048, or ``max_batch_size`` if that is more)
    wait for a batch: one pushed to a full queue is dropped, and ``on_drop``
    is called with the number dropped.

    An export that empties the queue stops the interval until the next push,
    so an idle exporter keeps no timer; with ``export_empty`` and batching
    disabled it exports every interval. Transient failures are retried three
    times. Any other failure drops the queue and disables exporting for 60
    seconds; the window ends after that, with no push or export needed. When
    the scope closes it exports what is left and waits up to
    ``shutdown_timeout`` for its exports, then interrupts them without
    waiting. ``"gzip"`` compression happens once, before the retries;
    ``body``'s effect runs after a successful post. At most 64 KiB of each
    response is read.

    The exports of a full batch or the interval run on the run that made the
    exporter, those a flush starts on the run of the flush."""
    interval = from_input_unsafe(export_interval).max(zero)
    timeout = from_input_unsafe(shutdown_timeout)
    snapshots = max_batch_size == "disabled" and export_empty
    batch_size = sys.maxsize if max_batch_size == "disabled" else max(max_batch_size, 1)
    default_queue_size = 2048 if max_batch_size == "disabled" else max(2048, batch_size)

    @gen
    def build():
        clock = yield from Clock()
        client = _client((yield from HttpClient()))
        request = _post(url, headers, label)
        flusher = yield from Flusher()
        scope = yield from Scope()
        runtime = yield from _WithFiber(lambda fiber: succeed(CapturedRuntime(fiber)))

        def send(items: list[Any]) -> Effect[None, Any]:
            payload, on_success = body(items)
            batch = request.set_body(payload)
            response = (
                batch.compress_body("gzip").flat_map(client.execute)
                if compression == "gzip"
                else client.execute(batch)
            )
            # The batch is delivered once the response starts, whatever its body does.
            delivered = response.tap(lambda _: on_success)
            return delivered.flat_map(_drain).with_tracer_enabled(False)

        batches = Batches(
            batch_size=batch_size,
            queue_size=default_queue_size if max_queue_size is None else max_queue_size,
            concurrency=_resolve_concurrency(concurrency),
            snapshots=snapshots,
        )
        timer = ExportTimer(batches, armed=Latch(snapshots), keep_armed=snapshots)
        workers = Workers(batches, timer, send, label=label, runtime=runtime, clock=clock)
        flush: Effect[None] = _WithFiber(workers.drain)

        @gen
        def install():
            # Sequential whatever the caller's scope: the flusher forgets the exporter, the
            # timer stops, then the last flush runs. Only these finalizers go in it: the
            # exports run with the caller's services, so what the client or body adds to its
            # ``Scope`` goes to the caller's.
            inner = yield from scope.fork("sequential")
            last_flush = flush.interruptible().timeout_option(timeout)
            shut_down = last_flush.and_then(sync(workers.close))
            yield from inner.add_finalizer(lambda _exit: shut_down)
            # An infinite interval never fires: no loop waits for it (Effect #10556).
            if interval.is_finite():
                yield from flush_every(interval, timer, flush).fork_in(inner)
            yield from flusher.register(flush).pipe(provide(inner))

        # An interrupted build leaves no part of it in the scope.
        yield from install.uninterruptible()

        def push(item: Any) -> None:
            # With no idle timer, the next push ends the disabled window.
            if workers.is_stopped():
                return
            pushed = batches.push(item)
            if pushed == "full batch":
                workers.start_full_batches()
            elif pushed == "queued":
                timer.armed.open_unsafe()
            elif on_drop is not None:
                on_drop(1)

        return Exporter(push)

    return build
