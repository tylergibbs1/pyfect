"""Ports of the titles Effect 4.2.1 added to ``effect/test/Effect.test.ts`` that pyfect meets:
``provideService`` call forms, how ``forEach`` and a record ``all`` read their input, a
callback cleanup that dies, deep generator nesting, ``onExit`` and handler arities.

Each test's docstring is the Effect test title. Adapted, with the reason:

- "provideService call forms": only the data-last form, built once and piped twice. A
  combinator that removes a requirement is curried and used with ``.pipe`` (pyright binds
  ``self`` first and would erase the wrong service), so the data-first form and Effect's
  tag-only ``provideService(Name)`` have no counterpart.

- "sequential looks up the iterator once": Effect counts reads of ``Symbol.iterator``; Python
  counts ``__iter__`` calls.
- "record reads every field when each execution starts": Effect counts a getter's reads; Python
  counts a mapping's ``__getitem__`` calls.
- "callback cleanup that suspends and then dies is awaited and added to the interruption":
  pyfect's ``callback`` gives the register function no ``AbortSignal``; the cleanup the
  register function returns is what an interrupt runs.
- "onExit keeps the original exit unless its finalizer fails, whether the finalizer suspends or
  returns an exit": an ``Exit`` is not an effect in pyfect, so the non-suspending finalizers
  return ``fx.succeed`` / ``fx.fail``.
- "passes handlers only the cause or error, however many parameters they declare": a handler
  taking ``*args`` counts them, as Effect's rest parameter and ``arguments.length`` do.
- "deeply nested generators complete, with and without an asynchronous innermost step": 20,000
  levels instead of 100,000, which keeps the test quick; every level is a fiber frame, not a
  Python stack frame, so the depth is limited by memory alone.
"""

from collections.abc import Callable, Iterator, Mapping
from typing import Any, Never

import pyfect as fx
from pyfect import testing
from pyfect.cause import Die
from pyfect.cause import fail as cause_fail
from pyfect.exit import fail as exit_fail


class Name(fx.Tag[str], key="Name"): ...


@testing.effect
def test_provide_service_call_forms():
    """provideService call forms"""
    greet = Name().map(lambda name: f"hello {name}")
    provide = fx.provide_service(Name, "curried last")
    assert (yield from greet.pipe(fx.provide_service(Name, "last"))) == "hello last"
    assert (yield from greet.pipe(provide)) == "hello curried last"
    assert (yield from greet.pipe(provide)) == "hello curried last"


@testing.effect
def test_sequential_looks_up_the_iterator_once():
    """sequential looks up the iterator once"""
    lookups = 0

    class Items:
        def __iter__(self) -> Iterator[int]:
            nonlocal lookups
            lookups += 1
            yield 3
            yield 2

    assert (yield from fx.for_each(Items(), fx.succeed)) == [3, 2]
    assert lookups == 1


@testing.effect
def test_record_reads_every_field_when_each_execution_starts():
    """record reads every field when each execution starts"""
    reads = 0

    class Record(Mapping[str, fx.Effect[None, str]]):
        def __getitem__(self, key: str) -> fx.Effect[None, str]:
            nonlocal reads
            if key == "b":
                reads += 1
                return fx.void
            return fx.fail("boom")

        def __iter__(self) -> Iterator[str]:
            return iter(("a", "b"))

        def __len__(self) -> int:
            return 2

    all_ = fx.all(Record())
    assert reads == 0
    yield from all_.flip()
    yield from all_.flip()
    assert reads == 2


@testing.effect
def test_callback_cleanup_that_suspends_and_then_dies_is_awaited_and_added_to_the_interruption():
    """callback cleanup that suspends and then dies is awaited and added to the interruption"""
    events: list[str] = []

    def register(_resume: Callable[[fx.Effect[None]], None]) -> fx.Effect[None]:
        return (
            fx.yield_now()
            .and_then(fx.sync(lambda: events.append("cleanup")))
            .and_then(fx.die("cleanup defect"))
        )

    def outer_finalizer(_: fx.Exit[None, Never]) -> fx.Effect[None]:
        return fx.sync(lambda: events.append("outer finalizer"))

    fiber = yield from fx.callback(register).on_exit(outer_finalizer).fork(start_immediately=True)
    yield from fiber.interrupt()
    ex = yield from fiber.await_exit()
    assert events == ["cleanup", "outer finalizer"]
    assert isinstance(ex, fx.Failure)
    assert ex.cause.has_interrupts
    assert any(isinstance(r, Die) and r.defect == "cleanup defect" for r in ex.cause.reasons)


def _nest(n: int, innermost: fx.Effect[int, str]) -> fx.Effect[int, str]:
    eff = innermost
    for _ in range(n):
        eff = _wrap(eff)
    return eff


def _wrap(inner: fx.Effect[int, str]) -> fx.Effect[int, str]:
    @fx.gen
    def outer():
        return (yield from inner) + 1

    return outer


def test_deeply_nested_generators_complete_with_and_without_an_asynchronous_innermost_step():
    """deeply nested generators complete, with and without an asynchronous innermost step"""
    depth = 20_000
    assert fx.run_sync_exit(_nest(depth, fx.succeed(0))) == fx.Success(depth)
    assert fx.run_blocking_exit(_nest(depth, fx.yield_now().as_(1))) == fx.Success(depth + 1)
    assert fx.run_sync_exit(_nest(depth, fx.fail("innermost"))) == exit_fail("innermost")


@testing.effect
def test_on_exit_keeps_the_original_exit_unless_its_finalizer_fails():
    """onExit keeps the original exit unless its finalizer fails, whether the finalizer suspends or returns an exit"""  # noqa: E501

    def suspending(result: fx.Effect[str, str]) -> Callable[[object], fx.Effect[str, Any]]:
        return lambda _: fx.yield_now().and_then(result)

    def returning(result: fx.Effect[str, str]) -> Callable[[object], fx.Effect[str, Any]]:
        return lambda _: result

    for make in (suspending, returning):
        passing = make(fx.succeed("ignored"))
        failing = make(fx.fail("finalizer"))
        assert (yield from fx.succeed(1).on_exit(passing).exit()) == fx.Success(1)
        assert (yield from fx.fail("body").on_exit(passing).exit()) == exit_fail("body")
        assert (yield from fx.succeed(1).on_exit(failing).exit()) == exit_fail("finalizer")
        both = yield from fx.fail("body").on_exit(failing).exit()
        assert isinstance(both, fx.Failure)
        assert both.cause == cause_fail("body") + cause_fail("finalizer")


class Boom(fx.TaggedError):
    pass


def test_passes_handlers_only_the_cause_or_error_however_many_parameters_they_declare():
    """passes handlers only the cause or error, however many parameters they declare"""
    failing: fx.Effect[Any, Boom] = fx.fail(Boom())

    def args_of(*args: object) -> fx.Effect[int]:
        return fx.succeed(len(args))

    results = [
        fx.run_sync_exit(failing.catch_cause(args_of)),
        fx.run_sync_exit(failing.catch_all(args_of)),
        fx.run_sync_exit(failing.pipe(fx.catch_tag(Boom, args_of))),
        fx.run_sync_exit(failing.catch_if(lambda _: True, args_of)),
        fx.run_sync_exit(failing.catch_cause_if(lambda _: True, args_of)),
        fx.run_sync_exit(failing.sandbox().catch_all(args_of)),
    ]
    assert results == [fx.Success(1)] * 6
