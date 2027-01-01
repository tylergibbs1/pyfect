"""Reads and writes inside ``atom.batch`` beyond Effect's tests: what a read there rebuilds
loses neither a failure nor a later rebuild."""

from collections.abc import Callable

import pytest
from oracle._atom_timers import FakeTimers, timers

from pyfect.reactivity import atom

__all__ = ["timers"]


class Broken(Exception):
    pass


def test_a_read_through_unobserved_atoms_sees_the_batch_so_far(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    total = count.map(lambda n: n * 2).map(lambda n: n + 1)
    assert registry.get(total) == 3
    seen: list[int] = []

    def body() -> None:
        registry.set(count, 2)
        seen.append(registry.get(total))

    atom.batch(body)
    assert seen == [5]


def test_a_finalizer_failing_under_a_read_is_raised_by_the_batch(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    doubled = count.map(lambda n: n * 2)
    builds: list[int] = []

    def read(get: atom.AtomContext) -> int:
        value = get(doubled)
        builds.append(value)

        def finalizer() -> None:
            if value == 2:
                raise Broken

        get.add_finalizer(finalizer)
        return value

    total = atom.make(read)
    registry.mount(total)
    seen: list[int] = []

    def body() -> None:
        registry.set(count, 2)
        seen.append(registry.get(total))

    with pytest.raises(Broken):
        atom.batch(body)
    assert seen == [4]
    assert builds == [2, 4]


def test_a_result_of_a_build_the_batch_outdated_does_not_end_its_rebuild(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    doubled = count.map(lambda n: n * 2)
    arrive: list[Callable[[], None]] = []

    def read(get: atom.AtomContext) -> int:
        value = get(doubled)
        arrive.append(lambda: get.set_self(value))
        return 0

    late = atom.make(read)
    registry.mount(late)

    def body() -> None:
        registry.set(count, 2)
        arrive[0]()

    atom.batch(body)
    assert registry.get(late) == 0
    arrive[1]()
    assert registry.get(late) == 4
