"""A write outside ``atom.batch`` beyond Effect's tests: dependents that share an ancestor see
one consistent set of values, and an atom nobody listens to still waits for its next read."""

from collections.abc import Callable

import pytest
from oracle._atom_timers import FakeTimers, timers

from pyfect.reactivity import atom
from pyfect.reactivity.atom_registry import AtomRegistryService

__all__ = ["timers"]

_CHANGES: dict[str, Callable[[AtomRegistryService, atom.Writable[int, int]], object]] = {
    "set": lambda registry, price: registry.set(price, 20),
    "update": lambda registry, price: registry.update(price, lambda n: n * 2),
    "modify": lambda registry, price: registry.modify(price, lambda n: (None, n * 2)),
}


@pytest.mark.parametrize("change", list(_CHANGES))
def test_every_way_to_write_gives_a_dependent_only_new_values(change: str, timers: FakeTimers):
    registry = timers.registry()
    price = atom.make(10)
    net = price.map(lambda p: p)
    label = atom.make(lambda get: (get(price), get(net)))
    seen: list[tuple[int, int]] = []
    registry.subscribe(label, seen.append)
    _CHANGES[change](registry, price)
    assert seen == [(20, 20)]


def test_a_refresh_gives_a_dependent_only_new_values(timers: FakeTimers):
    registry = timers.registry()
    stored = [10]
    price = atom.make(lambda _: stored[0])
    net = price.map(lambda p: p)
    label = atom.make(lambda get: (get(price), get(net)))
    seen: list[tuple[int, int]] = []
    registry.subscribe(label, seen.append)
    stored[0] = 20
    registry.refresh(price)
    assert seen == [(20, 20)]


def test_an_unobserved_dependent_is_rebuilt_only_when_read(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(1)
    builds: list[str] = []

    def reading(name: str) -> Callable[[atom.AtomContext], int]:
        def read(get: atom.AtomContext) -> int:
            builds.append(name)
            return get(count)

        return read

    heard, idle = atom.make(reading("heard")), atom.make(reading("idle"))
    below = idle.map(lambda n: n + 1)
    registry.mount(heard)
    assert registry.get(below) == 2
    builds.clear()

    registry.set(count, 2)
    assert builds == ["heard"]
    assert registry.get(below) == 3
    assert builds == ["heard", "idle"]


def test_a_failing_dependent_keeps_no_other_from_the_new_value(timers: FakeTimers):
    registry = timers.registry()
    count = atom.make(0)

    def refuse(n: int) -> int:
        if n == 1:
            raise ValueError("refused")
        return n

    refusing = count.map(refuse)
    doubled = count.map(lambda n: n * 2)
    registry.mount(refusing)
    seen: list[int] = []
    registry.subscribe(doubled, seen.append)
    heard: list[int] = []
    registry.subscribe(count, heard.append)

    with pytest.raises(ValueError, match="refused"):
        registry.set(count, 1)
    assert seen == [2]
    assert heard == [1]
    registry.set(count, 2)
    assert registry.get(refusing) == 2


def test_a_batch_in_a_listener_is_done_when_it_returns(timers: FakeTimers):
    registry = timers.registry()
    source, other = atom.make(0), atom.make(0)
    doubled = other.map(lambda n: n * 2)
    tripled = other.map(lambda n: n * 3)
    pair = atom.make(lambda get: (get(doubled), get(tripled)))
    registry.mount(pair)
    read_in_listener: list[tuple[int, int]] = []

    def listener(n: int) -> None:
        atom.batch(lambda: registry.set(other, n))
        read_in_listener.append(registry.get(pair))

    registry.subscribe(source, listener)
    atom.batch(lambda: registry.set(source, 1))
    assert read_in_listener == [(2, 3)]
