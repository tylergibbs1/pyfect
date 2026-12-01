"""A thread worker that is ready but never answers its close message, as Effect's
``NodeWorkerRunner.test.ts`` evaluates one, counting how often the platform kills it."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import cast

import pytest

import pyfect as fx
from pyfect import effect
from pyfect.deferred import Deferred
from pyfect.scope import CloseableScope, Scope
from pyfect.workers import ThreadWorker, WorkerPlatform, python_worker
from pyfect.workers._port import WorkerPort
from pyfect.workers._thread import current_parent


class UnresponsiveWorker:
    """``kills`` counts the kills; the worker's thread ends when the test's scope closes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.kills = 0
        self._monkeypatch = monkeypatch
        self._stop = threading.Event()

    def _target(self) -> None:
        parent = current_parent()
        assert parent is not None
        parent.post((0,), ())
        self._stop.wait()

    def _handle(self) -> ThreadWorker:
        owner = self

        class Counted(ThreadWorker):
            def start(self) -> WorkerPort:
                port = super().start()
                kill = cast("Callable[[WorkerPort], None]", type(port).kill)

                def counted(worker: WorkerPort) -> None:
                    owner.kills += 1
                    kill(worker)

                owner._monkeypatch.setattr(type(port), "kill", counted)
                return port

        return Counted(self._target)

    def start(
        self, provide_timeout: Callable[[fx.Effect[None]], fx.Effect[None]]
    ) -> fx.Effect[CloseableScope, object, Scope]:
        """Run the worker in a scope of its own, with ``provide_timeout`` around the run, and
        give that scope once the worker is ready."""

        @effect.gen
        def started():
            yield from fx.add_finalizer(lambda _: fx.sync(self._stop.set))
            scope = yield from fx.scope.make()
            ready = yield from Deferred[None].make()
            running = (
                WorkerPlatform()
                .flat_map(lambda platform: platform.spawn(0))
                .flat_map(
                    lambda worker: worker.run(
                        lambda _: fx.void, on_spawn=ready.succeed(None).as_void()
                    )
                )
                .pipe(fx.provide(python_worker.layer(lambda _: self._handle())))
                .or_die()
            )
            yield from provide_timeout(running).fork_in(scope)
            yield from ready.wait()
            return scope

        return started
