"""How a concurrent parse ends (Effect's ``iterateConcurrent``): the first
child that ends the parse decides it, children still running are
interrupted, and a child that fails after that adds its own cause (its
interruption aside), its typed errors elected to defects beside a defect."""

from __future__ import annotations

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.cause import Cause, Die, Fail
from pyfect.deferred import Deferred
from pyfect.exit import Failure
from pyfect.schema import getter as G
from pyfect.schema import transformation as T
from pyfect.schema.issue import Composite, InvalidValue


def _decoding(getter: G.Getter[str, str]) -> S.Bottom[str, str]:
    return S.String.pipe(S.decode(T.Transformation(getter, G.passthrough())))


def _messages(cause: Cause[S.SchemaError]) -> list[str]:
    return [r.error.message for r in cause.reasons if isinstance(r, Fail)]


def _echo(value: str, _: object) -> fx.Effect[str]:
    return fx.sync(lambda: value)


# Each child starts at once (Effect's ``forkUnsafe`` with ``startImmediately``).
# The second wakes the first, which runs at once, nested in the second's run, and
# ends the parse; the second's own failure, still in that run, is added
# (Effect-TS/effect#12054; before it, that failure was lost). The outcomes were
# recorded from Effect's main (cacf76f13) under Node with the same schemas.


@testing.effect
def test_a_child_that_wakes_the_deciding_one_and_dies_adds_its_defect():
    boom = RuntimeError("boom")
    released = yield from Deferred[None].make()

    def mismatch(value: str, _: object) -> fx.Effect[str, InvalidValue]:
        return released.wait().and_then(fx.fail(InvalidValue({"message": "bad"})))

    def release_then_die(value: str, _: object) -> fx.Effect[str]:
        return released.succeed(None).and_then(fx.die(boom)).uninterruptible()

    schema = S.Tuple(
        _decoding(G.transform_effect(mismatch)), _decoding(G.transform_effect(release_then_die))
    )
    exit = yield from S.decode_unknown_effect(schema)(("a", "b"), concurrency=2).exit()

    assert isinstance(exit, Failure)
    decided, late = exit.cause.reasons
    assert isinstance(decided, Die)
    assert isinstance(decided.defect, Composite)
    assert late == Die(boom)


@testing.effect
def test_a_child_that_wakes_the_deciding_one_and_mismatches_adds_its_mismatch():
    released = yield from Deferred[None].make()

    def first(value: str, _: object) -> fx.Effect[str, InvalidValue]:
        return released.wait().and_then(fx.fail(InvalidValue({"message": "first"})))

    def second(value: str, _: object) -> fx.Effect[str, InvalidValue]:
        return (
            released.succeed(None)
            .and_then(fx.fail(InvalidValue({"message": "second"})))
            .uninterruptible()
        )

    schema = S.Tuple(_decoding(G.transform_effect(first)), _decoding(G.transform_effect(second)))
    exit = yield from S.decode_unknown_effect(schema)(("a", "b"), concurrency=2).exit()

    assert isinstance(exit, Failure)
    assert _messages(exit.cause) == ["first\n  at [0]", "second"]


# Recorded from Effect 4.1.5 under Node with the same schema: the deciding mismatch first.
@testing.live
def test_an_uninterruptible_child_that_dies_after_the_deciding_one_adds_its_defect():
    boom = RuntimeError("boom")

    def mismatch(value: str, _: object) -> fx.Effect[str, InvalidValue]:
        return fx.yield_now().and_then(fx.fail(InvalidValue({"message": "bad"})))

    def die_late(value: str, _: object) -> fx.Effect[str]:
        return fx.sleep("20 millis").and_then(fx.die(boom)).uninterruptible()

    schema = S.Tuple(
        _decoding(G.transform_effect(mismatch)), _decoding(G.transform_effect(die_late))
    )
    exit = yield from S.decode_unknown_effect(schema)(("a", "b"), concurrency=2).exit()

    assert isinstance(exit, Failure)
    decided, late = exit.cause.reasons
    assert isinstance(decided, Die)
    assert isinstance(decided.defect, Composite)
    assert late == Die(boom)


def test_synchronous_children_after_the_last_effectful_one_are_parsed_once():
    schema = S.Tuple(_decoding(G.transform_effect(_echo)), S.String, S.String)
    for concurrency in (2, "unbounded"):
        exit = S.decode_unknown_exit(schema)(("a", 1, 2), concurrency=concurrency, errors="all")
        assert isinstance(exit, Failure)
        assert _messages(exit.cause) == ["Expected string\n  at [1]\nExpected string\n  at [2]"]


@testing.effect
def test_a_parse_interrupted_while_it_ends_reports_the_childs_mismatch():
    """The mismatch, a defect beside the cleanup's, is what the interrupted fiber reports,
    not the exception the workers end the parse with. As in Effect, whose workers fail with
    the outcome itself."""
    started, finish = Deferred[None](), Deferred[None]()
    boom = RuntimeError("cleanup")

    def mismatch(value: str, _: object) -> fx.Effect[str, InvalidValue]:
        return fx.yield_now().and_then(fx.fail(InvalidValue({"message": "bad"})))

    def dies_cleaning_up(value: str, _: object) -> fx.Effect[str]:
        cleanup = started.succeed(None).and_then(finish.wait()).and_then(fx.die(boom))
        return fx.never.on_interrupt(cleanup)

    schema = S.Tuple(
        _decoding(G.transform_effect(mismatch)), _decoding(G.transform_effect(dies_cleaning_up))
    )
    parse = S.decode_unknown_effect(schema)(("a", "b"), concurrency=2)
    fiber = yield from parse.fork()
    yield from started.wait()
    fiber.interrupt_as_unsafe(None)
    yield from finish.succeed(None)
    exit = yield from fiber.await_exit()

    assert isinstance(exit, Failure)
    assert [type(defect) for defect in exit.cause.defects] == [Composite, RuntimeError]
    assert exit.cause.has_interrupts
