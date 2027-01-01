"""A stream that ends while one of its finalizers dies fails with both ``Done`` and the defect.
Whoever pulls it must not take that for a plain end."""

from __future__ import annotations

import re
from typing import Any

import _source
import pytest
from oracle._atom_timers import FakeTimers, timers

import pyfect as fx
from pyfect import schedule, stream
from pyfect.errors import Done
from pyfect.http import multipart
from pyfect.persistence.persisted_queue._queue import retry_delay
from pyfect.reactivity import async_result, atom
from pyfect.reactivity.async_result import Failure

__all__ = ["timers"]

DEFECT = ValueError("finalizer")
DIED = fx.cause.die(DEFECT)


def _dying[A](*items: A) -> stream.Stream[A]:
    return stream.make(*items).ensuring(fx.die(DEFECT))


def test_a_stream_atom_holds_the_defect_and_its_last_value(timers: FakeTimers) -> None:
    dying = atom.make(_dying(1))
    registry = timers.registry()
    cancel = registry.mount(dying)
    timers.advance(0)
    result = registry.get(dying)
    assert isinstance(result, Failure)
    assert result.cause == DIED
    assert async_result.value(result) == fx.Some(1)
    cancel()


@pytest.mark.parametrize("items", [(), (1,)], ids=["no items", "an item"])
def test_a_pull_atom_holds_the_defect(timers: FakeTimers, items: tuple[int, ...]) -> None:
    dying = atom.pull(_dying(*items))
    registry = timers.registry()
    cancel = registry.mount(dying)
    for _ in items:
        timers.advance(0)
        assert not isinstance(registry.get(dying), Failure)
        registry.set(dying, None)
    timers.advance(0)
    result = registry.get(dying)
    assert isinstance(result, Failure)
    assert result.cause == DIED
    cancel()


def test_a_multipart_body_cut_off_by_the_defect_fails_with_it() -> None:
    body = b'--b\r\nContent-Disposition: form-data; name="f"\r\n\r\nval'
    headers = {"content-type": "multipart/form-data; boundary=b"}
    parts = _dying(body).pipe_through_channel(multipart.make_channel(headers)).run_collect()
    assert fx.run_blocking_exit(parts) == fx.Failure(DIED)


def test_a_retry_schedule_fails_with_the_defect() -> None:
    def step(_now: float, _attempt: int) -> fx.Effect[Any, Done[None]]:
        return fx.fail(Done()).ensuring(fx.die(DEFECT))

    dying: schedule.Schedule[Any, int] = schedule.from_step(fx.succeed(step))
    assert fx.run_blocking_exit(retry_delay(dying, 1)) == fx.Failure(DIED)


_MAY_ASK_ONLY_FOR_A_DONE = {
    "pull.py",  # its home, and ``filter_no_done``
    "channel/_merge.py",  # says which side ended; the exit is ``done_exit_from_cause``'s
    "tx_queue/_queue.py",  # a queue's own exit, in which ``end`` puts nothing beside the ``Done``
}


def test_a_streams_end_is_read_with_filter_done() -> None:
    """``is_done_cause`` is true of a cause that also holds a defect, so code that reads a
    pull's end with it drops the defect. ``filter_done`` and ``done_exit_from_cause`` keep it."""
    asking = {
        str(path.relative_to(_source.SRC))
        for path in _source.files(_source.SRC)
        if re.search(r"\bis_done_cause\(", _source.text(path))
    }
    assert asking == _MAY_ASK_ONLY_FOR_A_DONE
