"""The OTLP exporter, pushed to from several threads while its timer, full batches and flushes
export. Its state is in closures, so the shared-state scan does not see it."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from typing import Any

import pyfect as fx
from pyfect import layer
from pyfect.http import body as http_body
from pyfect.http import client, response
from pyfect.http.client import HttpClient
from pyfect.http.request import HttpClientRequest
from pyfect.http.response import HttpClientResponse
from pyfect.observability import otlp_exporter
from pyfect.observability.otlp_exporter import Exporter, Flusher, FlusherService

from ._hammer import THREADS, Case, expect, on_threads

ITEMS = 50
FLUSH_EVERY = 25


def _make(
    scope: fx.CloseableScope,
    max_batch_size: int,
    sent: Callable[[list[int]], None],
    *,
    max_queue_size: int | None = None,
    on_drop: Callable[[int], object] | None = None,
) -> tuple[Exporter, FlusherService]:
    """An exporter on a 1 ms interval, whose client hands each batch it is posted to ``sent``."""

    def answer(request: HttpClientRequest) -> HttpClientResponse:
        assert isinstance(request.body, http_body.Bytes)
        sent(json.loads(request.body.body))
        return response.make(request)

    def body(items: list[Any]) -> tuple[http_body.HttpBody, fx.Effect[None]]:
        return http_body.text(json.dumps(items), "application/json"), fx.void

    @fx.gen
    def build():
        exporter = yield from otlp_exporter.make(
            url="http://collector.invalid/v1/logs",
            headers=None,
            label="cross-run",
            export_interval="1 millis",
            max_batch_size=max_batch_size,
            body=body,
            shutdown_timeout="1 second",
            max_queue_size=max_queue_size,
            on_drop=on_drop,
        )
        return exporter, (yield from Flusher())

    http = client.make_with(lambda requests: requests.map(answer), fx.succeed)
    return fx.run_blocking(
        build.pipe(fx.provide_service(HttpClient, http))
        .pipe(layer.provide(otlp_exporter.layer_flusher))
        .pipe(fx.scope.provide(scope))
    )


def _shared_exporter() -> list[str]:
    batches: list[list[int]] = []
    unsent: list[int] = []
    scope = fx.CloseableScope()
    exporter, flusher = _make(scope, 8, batches.append)

    def work(i: int) -> None:
        for n in range(ITEMS):
            exporter.push(i * ITEMS + n)
            if n % FLUSH_EVERY == 0:
                fx.run_blocking(flusher.flush)
                sent = {item for batch in list(batches) for item in batch}
                unsent.extend(set(range(i * ITEMS, i * ITEMS + n + 1)) - sent)

    problems = on_threads(work)
    fx.run_blocking(flusher.flush)
    # Waits for the exports the timer and full batches started.
    fx.run_blocking(scope.close(fx.Success(None)))
    times = Counter(item for batch in batches for item in batch)
    total = THREADS * ITEMS
    return (
        problems
        + expect("items lost", sum(times[item] == 0 for item in range(total)), 0)
        + expect("items sent twice", sum(count > 1 for count in times.values()), 0)
        + expect("empty requests", sum(not batch for batch in batches), 0)
        + expect("items a flush returned without sending", unsent, [])
    )


def _full_queue() -> list[str]:
    """More pushes than the queue has room for: each item is sent or counted as dropped."""
    batches: list[list[int]] = []
    dropped: list[int] = []
    scope = fx.CloseableScope()
    exporter, _ = _make(scope, 1_000, batches.append, max_queue_size=20, on_drop=dropped.append)

    def work(i: int) -> None:
        for n in range(ITEMS):
            exporter.push(i * ITEMS + n)

    problems = on_threads(work)
    fx.run_blocking(scope.close(fx.Success(None)))
    times = Counter(item for batch in batches for item in batch)
    return (
        problems
        + expect("items sent and dropped", len(times) + sum(dropped), THREADS * ITEMS)
        + expect("items sent twice", sum(count > 1 for count in times.values()), 0)
        + expect("most items in a batch", max(map(len, batches)) <= 20, True)
    )


CASES = [
    Case("OtlpExporter", (Exporter,), _shared_exporter),
    Case("OtlpExporter with a full queue", (Exporter,), _full_queue),
]
