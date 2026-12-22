"""``for_each`` / ``all``: a child fails while its siblings are still being started, by a
later item's first step or by ``f`` itself. The rest is not started, every failure is kept,
and the call ends only once the children it interrupted have (Effect-TS/effect#12054)."""

import pytest

import pyfect as fx
from pyfect.cause import fail
from pyfect.testing import run_test as run


def test_the_mapped_effect_is_skipped_when_the_mapper_fails_a_running_sibling():
    """Effect Effect.test.ts: skips the mapped effect when the mapper fails a
    running sibling."""
    started: list[int] = []

    @fx.gen
    def program():
        gate = fx.Deferred[None, str]()

        def f(i: int) -> fx.Effect[None, str]:
            if i == 0:
                return gate.wait()
            gate.done_unsafe(fx.Failure(fail("failure")))
            return fx.sync(lambda: started.append(i))

        return (yield from fx.for_each([0, 1], f, concurrency=2).exit())

    assert run(program) == fx.Failure(fail("failure"))
    assert started == []


def test_a_failure_the_mapper_returns_is_kept_beside_the_sibling_it_failed():
    """Effect Effect.test.ts: preserves a failed Exit returned by a mapper that
    fails a sibling."""

    @fx.gen
    def program():
        gate = fx.Deferred[None, str]()

        def f(i: int) -> fx.Effect[None, str]:
            if i == 0:
                return gate.wait()
            gate.done_unsafe(fx.Failure(fail("sibling")))
            return fx.fail("mapper")

        return (yield from fx.for_each([0, 1], f, concurrency=2).exit())

    assert run(program) == fx.Failure(fail("sibling") + fail("mapper"))


def test_a_mapper_that_raises_after_failing_a_sibling_keeps_both():
    """The defect joins the sibling's failure, which it elects to a defect too."""
    boom = RuntimeError("mapper")

    @fx.gen
    def program():
        gate = fx.Deferred[None, str]()

        def f(i: int) -> fx.Effect[None, str]:
            if i == 0:
                return gate.wait()
            gate.done_unsafe(fx.Failure(fail("sibling")))
            raise boom

        return (yield from fx.for_each([0, 1], f, concurrency=2).exit())

    ex = run(program)
    assert isinstance(ex, fx.Failure)
    assert ex.cause.defects == ("sibling", boom)
    assert len(ex.cause.reasons) == 2


def test_pending_work_is_skipped_when_a_sibling_fails_during_startup():
    """Effect Effect.test.ts: skips pending work when a sibling fails during
    startup."""
    started: list[int] = []

    @fx.gen
    def program():
        gate = fx.Deferred[None, str]()
        effects = [gate.wait(), gate.fail("failure"), fx.sync(lambda: started.append(2))]
        return (yield from fx.all(effects, concurrency=2).exit())

    assert run(program) == fx.Failure(fail("failure"))
    assert started == []


def test_a_worker_that_fails_a_sibling_and_then_fails_adds_its_failure():
    """Effect Effect.test.ts: preserves both failures when a worker fails a
    sibling during startup."""

    @fx.gen
    def program():
        gate = fx.Deferred[None, str]()
        worker = gate.fail("sibling").and_then(fx.fail("worker"))
        return (yield from fx.all([gate.wait(), worker], concurrency=2).exit())

    assert run(program) == fx.Failure(fail("sibling") + fail("worker"))


def test_the_call_waits_for_workers_interrupted_during_startup():
    """Effect Effect.test.ts: waits for interrupted workers when a sibling fails
    during startup."""

    @fx.gen
    def program():
        gate, release = fx.Deferred[None, str](), fx.Deferred[None]()
        worker = gate.fail("failure").and_then(fx.never).on_interrupt(release.wait())
        fiber = yield from fx.all([gate.wait(), worker], concurrency=2).fork(start_immediately=True)
        ended_early = fiber.poll_unsafe() is not None
        yield from release.succeed(None)
        return ended_early, (yield from fiber.await_exit())

    assert run(program) == (False, fx.Failure(fail("failure")))


def test_a_worker_that_interrupts_the_caller_during_refill_is_joined():
    """Effect Effect.test.ts: joins a worker that interrupts its parent during
    refill."""
    callers: list[fx.Fiber[object]] = []

    @fx.gen
    def program():
        gate, release = fx.Deferred[None](), fx.Deferred[None]()
        interrupts_caller = fx.sync(lambda: callers[0].interrupt_as_unsafe(None))
        effects: list[fx.Effect[None]] = [
            gate.wait(),
            fx.never,
            interrupts_caller.and_then(fx.never).on_interrupt(release.wait()),
        ]
        caller = yield from fx.all(effects, concurrency=2).fork(start_immediately=True)
        callers.append(caller)
        yield from gate.succeed(None)
        ended_early = caller.poll_unsafe() is not None
        yield from release.succeed(None)
        return ended_early, (yield from caller.await_exit())

    ended_early, ex = run(program)
    assert not ended_early
    assert isinstance(ex, fx.Failure) and ex.cause.has_interrupts


def test_an_item_that_ends_a_sibling_as_it_is_started_runs_once():
    """The sibling's end leaves room for another item while this one is still being
    started: that must be the next item, not this one again."""
    started: list[int] = []

    @fx.gen
    def program():
        gates = [fx.Deferred[None](), fx.Deferred[None]()]

        def f(i: int) -> fx.Effect[int]:
            started.append(i)
            if i < 2:
                return gates[i].wait().as_(i)
            ends_sibling = gates[1].succeed(None) if i == 2 else fx.void
            return ends_sibling.and_then(fx.yield_now()).as_(i)

        fiber = yield from fx.for_each(range(5), f, concurrency=2).fork(start_immediately=True)
        yield from gates[0].succeed(None)
        return (yield from fiber.join())

    assert run(program) == [0, 1, 2, 3, 4]
    assert started == [0, 1, 2, 3, 4]


def test_ctrl_c_in_the_mapper_during_refill_interrupts_and_awaits_the_workers():
    log: list[str] = []

    @fx.gen
    def program():
        gate = fx.Deferred[None]()

        def f(i: int) -> fx.Effect[None]:
            if i == 0:
                return gate.wait()
            if i == 1:
                return fx.never.on_interrupt(fx.sync(lambda: log.append("worker")))
            raise KeyboardInterrupt

        yield from fx.yield_now().and_then(gate.succeed(None)).fork()
        yield from fx.for_each(range(3), f, concurrency=2).ensuring(
            fx.sync(lambda: log.append("caller"))
        )

    with pytest.raises(KeyboardInterrupt):
        fx.run_blocking(program)
    assert log == ["worker", "caller"]
