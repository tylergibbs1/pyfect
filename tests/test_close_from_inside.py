"""Work that closes the scope owning what it works for. The owner's finalizer interrupts the
work and waits for it, so that close waited for its own end, for good (Effect #12088 fixed
``RcRef``; ``Pool``'s test is in ``test_pool.py``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Never

import pyfect as fx
from pyfect import testing
from pyfect.cluster._resource_map import ResourceMap

DONE = fx.Success(None)


@testing.effect
def test_a_lookup_can_close_the_scope_that_owns_the_resource_map():
    released: list[str] = []
    owner = fx.CloseableScope()

    def lookup(key: str) -> fx.Effect[Never, Never, fx.Scope]:
        return (
            fx.acquire_release(fx.succeed(key), lambda a, _e: fx.sync(lambda: released.append(a)))
            .and_then(fx.yield_now())
            .and_then(owner.close(DONE))
            .and_then(fx.never)
        )

    made = yield from ResourceMap.make(lookup).pipe(fx.provide_service(fx.Scope, owner))
    getter = yield from made.get("key").fork(start_immediately=True)
    yield from testing.adjust(0)

    ex = getter.poll_unsafe()
    assert isinstance(ex, fx.Failure)
    assert ex.cause.has_interrupts_only
    assert released == ["key"]


@testing.effect
def test_a_flush_can_close_the_scope_that_owns_the_batched_logger():
    events: list[object] = []
    owner = fx.CloseableScope()

    def flush(batch: Sequence[object]) -> fx.Effect[None]:
        events.append(batch)
        return owner.close(DONE).and_then(fx.sync(lambda: events.append("closed")))

    batched = yield from (
        fx.Logger.make(lambda options: options.message)
        .batched(window="1 second", flush=flush)
        .pipe(fx.provide_service(fx.Scope, owner))
    )
    yield from fx.log("first").pipe(fx.provide(fx.logger.layer([batched])))
    yield from testing.adjust("1 second")

    assert events == [[("first",)], "closed"]
