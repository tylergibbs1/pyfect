"""An operator that pulls on without writing anything gives other fibers a turn.

Its loop goes round for as long as it skips what it pulls. Written as a generator, over a pull
that is a plain success, such a loop used to stay in one op: it never reached the step budget, so
nothing could interrupt it and nothing else ran on its thread (Effect #12487 fixed
``changesWithEffect``). Every operator with such a loop is a case here; a new one pulls through
``as_own_op`` (``pyfect.channel._loop``) or an op-counting primitive, and is added."""

from collections.abc import Callable
from typing import Any

import pytest

import pyfect as fx
from pyfect import sink, stream, testing
from pyfect.result import Err, Ok, Result

_LIMIT = 10_000


class _Skip:
    """Says to skip each item. It stops at ``_LIMIT`` calls, which ends a loop that never
    yields, so that it fails its test instead of hanging it."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, *_: object) -> bool:
        self.calls += 1
        return self.calls < _LIMIT

    def effect(self, *_: object) -> fx.Effect[bool]:
        return fx.succeed(self())


type _Ints = stream.Stream[int]


def _filter_map_effect(ints: _Ints, skip: _Skip) -> fx.Effect[Any]:
    def keep(n: int) -> fx.Effect[Result[int, None]]:
        return fx.succeed(Err(None) if skip() else Ok(n))

    return ints.filter_map_effect(keep).take(1).run_drain()


def _partition_queue(ints: _Ints, skip: _Skip) -> fx.Effect[Any]:
    def split(n: int) -> Result[int, int]:
        if not skip():
            raise AssertionError("the partition never gave another fiber a turn")
        return Ok(n)

    return fx.scoped(ints.partition_queue(split, capacity="unbounded").and_then(fx.never))


def _sink_fold(ints: _Ints, skip: _Skip) -> fx.Effect[Any]:
    def same(state: int, _: int) -> fx.Effect[int]:
        return fx.succeed(state)

    # Through the channel: ``run`` and the other sink methods wrap the pull.
    folding = sink.to_channel(sink.fold(lambda: 0, lambda _: skip(), same))
    return ints.channel.pipe_to(folding).run_drain()


_LOOPS: dict[str, Callable[[_Ints, _Skip], fx.Effect[Any]]] = {
    "filter": lambda ints, skip: ints.filter(lambda _: not skip()).take(1).run_drain(),
    "filter_effect": lambda ints, skip: (
        ints.filter_effect(lambda _: fx.succeed(not skip())).take(1).run_drain()
    ),
    "filter_map_effect": _filter_map_effect,
    "drop_while": lambda ints, skip: ints.drop_while(skip).take(1).run_drain(),
    "drop_while_effect": lambda ints, skip: ints.drop_while_effect(skip.effect).take(1).run_drain(),
    "changes_with": lambda ints, skip: ints.changes_with(skip).take(2).run_drain(),
    "changes_with_effect": lambda ints, skip: (
        ints.changes_with_effect(skip.effect).take(2).run_drain()
    ),
    "partition_queue": _partition_queue,
    "sink.fold": _sink_fold,
}


@pytest.mark.parametrize("name", list(_LOOPS))
@testing.effect
def test_a_loop_that_writes_nothing_can_be_interrupted(name: str):
    skip = _Skip()
    ones = stream.from_pull(fx.succeed(fx.succeed((1,))))
    fiber = yield from _LOOPS[name](ones, skip).fork()
    for _ in range(3):  # a partition feeds its queues on a fiber of its own
        yield from fx.yield_now()
    assert 0 < skip.calls < _LIMIT
    yield from fiber.interrupt()
    ex = yield from fiber.await_exit()
    assert isinstance(ex, fx.Failure)
    assert ex.cause.has_interrupts_only
