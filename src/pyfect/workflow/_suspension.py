"""Suspending a workflow run, and the count of in-flight activities that a
suspension waits for (Effect's ``Workflow.suspend`` /
``wrapActivityResult``)."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable, Generator
from typing import Any, Literal, Never

from pyfect._core import Effect, _Callback, _WithFiber
from pyfect._effect_args import require_effect
from pyfect._fiber import Fiber
from pyfect._stack_frame import StackTrace
from pyfect.cause import Cause
from pyfect.context import Context, Tag
from pyfect.effect import context, gen, provide_service, succeed, sync, yield_now
from pyfect.exit import Exit, Success
from pyfect.scope import acquire_use_release
from pyfect.workflow._result import Suspended
from pyfect.workflow._services import WorkflowInstance, WorkflowInstanceService


def _park(instance: WorkflowInstanceService, annotations: Context[Any] | None) -> Effect[Never]:
    def register(fiber: Fiber[Any, Any]) -> Effect[Never]:
        def park(_resume: Callable[[Effect[Never]], None]) -> None:
            instance.suspended = True
            fiber.interrupt_as_unsafe(fiber.id, annotations)

        return _Callback(park)

    return _WithFiber(register).interruptible()


def suspend(instance: WorkflowInstanceService) -> Effect[Never]:
    """Mark ``instance`` suspended and interrupt the current fiber, so the
    run stops until it is resumed."""
    return _park(instance, None)


def suspend_with(instance: WorkflowInstanceService, cause: Cause[Any]) -> Effect[Never]:
    """``suspend``, keeping the annotations of the interrupts in ``cause``
    that stopped the branches. A branch can stop on an engine interrupt, such
    as a runner shutdown abandoning an activity, rather than on a durable
    wait; the engine must still see that interrupt to replay the run instead
    of storing it as suspended."""
    return _park(instance, cause.annotations.pipe(Context.omit(StackTrace)))


def add_cause(instance: WorkflowInstanceService, cause: Cause[Never] | None) -> None:
    """Add ``cause``, if any, to what suspended the run of ``instance``."""
    if cause is not None:
        instance.cause = cause if instance.cause is None else instance.cause + cause


class _Registration:
    __slots__ = ("instance", "state")

    def __init__(self, instance: WorkflowInstanceService) -> None:
        self.instance = instance
        self.state: Literal["pending", "adopted", "released"] = "pending"


class _PendingActivityRegistration(
    Tag[_Registration], key="effect/workflow/Workflow/PendingActivityRegistration"
):
    pass


def _register(instance: WorkflowInstanceService) -> _Registration:
    state = instance.activity_state
    if state.count == 0:
        state.latch.close_unsafe()
    state.count += 1
    return _Registration(instance)


def _adopt(ctx: Context[Any], instance: WorkflowInstanceService) -> _Registration | None:
    found = ctx.get_option(_PendingActivityRegistration)
    if found is None or found.value.instance is not instance:
        return None
    pending = found.value
    if pending.state != "pending":
        raise RuntimeError(
            "Workflow.wrapActivityResult: pending child registration has already been consumed"
        )
    pending.state = "adopted"
    return pending


def _release(registration: _Registration) -> None:
    if registration.state == "released":
        return
    registration.state = "released"
    state = registration.instance.activity_state
    state.count -= 1
    if state.count == 0:
        state.latch.open_unsafe()


def _wait_for_zero(instance: WorkflowInstanceService) -> Effect[None]:
    def body() -> Generator[Effect[Any], Any]:
        state = instance.activity_state
        while True:
            if state.count > 0:
                yield from state.latch.wait()
                yield from yield_now()
                continue
            yield from yield_now()
            if state.count == 0:
                return

    return gen(body)


def wrap_activity_result[A, E, R](
    effect: Effect[A, E, R], is_suspend: Callable[[A], bool]
) -> Effect[A, E, R | WorkflowInstance]:
    """Run ``effect`` as an in-flight activity of the current run. When it
    succeeds with a value ``is_suspend`` accepts, wait for the run's other
    in-flight activities to finish (or suspend) before going on, so a
    suspension never cuts short a sibling's work. A ``Suspended`` result's
    cause is added to the run's."""
    require_effect(effect, "effect")

    def with_context(ctx: Context[Any]) -> Effect[A, E, R]:
        instance = ctx.get_unsafe(WorkflowInstance)

        def release(registration: _Registration, ex: Exit[A, E]) -> None:
            _release(registration)
            if isinstance(ex, Success) and isinstance(ex.value, Suspended):
                add_cause(instance, ex.value.cause)

        # Outside the release: a race must be able to interrupt the wait.
        return acquire_use_release(
            sync(lambda: _adopt(ctx, instance) or _register(instance)),
            lambda _: effect,
            lambda registration, ex: sync(lambda: release(registration, ex)),
        ).tap(lambda value: _wait_for_zero(instance) if is_suspend(value) else succeed(None))

    return context().flat_map(with_context)


def with_pending_activity[A, E, R](effect: Effect[A, E, R]) -> Effect[A, E, R]:
    """Count ``effect`` (a child workflow's execution) as in flight before
    any of it runs. ``wrap_activity_result`` adopts the registration of an
    awaited child once it is dispatched; a discarded one's is released when
    its dispatch returns."""
    require_effect(effect, "effect")

    def with_context(ctx: Context[Any]) -> Effect[A, E, R]:
        found = ctx.get_option(WorkflowInstance)
        if found is None:
            return effect
        instance = found.value
        return acquire_use_release(
            sync(lambda: _register(instance)),
            lambda registration: effect.pipe(
                provide_service(_PendingActivityRegistration, registration)
            ),
            lambda registration, _: sync(lambda: _release(registration)),
        )

    return context().flat_map(with_context)


__all__ = ["add_cause", "suspend", "suspend_with", "with_pending_activity", "wrap_activity_result"]
