"""Who is told that a fiber ended, and that a fiber forgets those who stopped waiting."""

from collections.abc import Callable
from typing import Any

import pyfect as fx

type Observer = Callable[[fx.Exit[Any, Any]], None]


def test_a_waiter_interrupted_before_the_fiber_ends_is_no_longer_observing_it():
    @fx.gen
    def program():
        fiber = yield from fx.never.fork(start_immediately=True)
        for _ in range(3):
            waiter = yield from fiber.await_exit().fork(start_immediately=True)
            yield from waiter.interrupt()
        return len(fiber._observers)  # pyright: ignore[reportPrivateUsage]

    assert fx.run_blocking(program) == 0


def test_an_observer_added_as_the_fiber_ends_on_another_thread_is_told():
    """The fiber hands its observers over just before the new one joins them."""

    class EndsFirst(list[Observer]):
        def __init__(self, end: Callable[[], object]) -> None:
            super().__init__()
            self._end = end

        def append(self, observer: Observer, /) -> None:
            self._end()
            super().append(observer)

    seen: list[fx.Exit[Any, Any]] = []

    @fx.gen
    def program():
        gate = yield from fx.Deferred[int].make()
        fiber = yield from gate.wait().fork(start_immediately=True)
        fiber._observers = EndsFirst(  # pyright: ignore[reportPrivateUsage]
            lambda: gate.done_unsafe(fx.Success(1))
        )
        fiber.add_observer_unsafe(seen.append)

    fx.run_blocking(program)
    assert seen == [fx.Success(1)]
