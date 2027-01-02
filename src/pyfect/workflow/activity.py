"""Named steps of a workflow whose results the engine stores (Effect's
``effect/workflow/Activity``)::

    charge = activity.make(
        name="charge",
        success=S.String,
        error=S.String,
        execute=payments.charge(order),
    )
    charge_id = yield from charge

An activity is an effect. Run inside a workflow, its exit is stored
(encoded by its schemas), and a replay of the workflow gets the stored exit
back instead of running it again. It runs at least once, not exactly once:
a run that stops before the exit is stored (on a cluster, when a runner
loses the workflow's shard, also when a shard-lock refresh times out under
load) leaves it to run again, so make it idempotent (``idempotency_key``).
An activity interrupted from outside is retried (up to 10 times,
exponential from 400 ms, at most 10 s apart; ``interrupt_retry_policy``
changes that).

Only completed results are stored: an activity that suspends (waiting on
a child workflow or a durable clock) runs again when the workflow
replays, so its side effects before the suspension must be idempotent.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable, Generator, Sequence
from typing import Any, Generic, Never, Protocol, TypeVar, cast, overload

from pyfect._core import Effect
from pyfect._effect_args import require_effect
from pyfect._effect_base import Step
from pyfect._fiber import Fiber
from pyfect.cause import Cause, Fail
from pyfect.clock import current_time_millis
from pyfect.context import Context, Reference, TagLike
from pyfect.effect import (
    context,
    die,
    fail,
    fail_cause,
    from_exit,
    gen,
    provide_service,
    succeed,
    suspend,
    sync,
)
from pyfect.exit import Exit, Success
from pyfect.pull import catch_done
from pyfect.random import Random
from pyfect.schedule import CurrentMetadata, Schedule, exponential, min, spaced, to_step
from pyfect.schedule import Metadata as ScheduleMetadata
from pyfect.schedule._drive import from_options
from pyfect.schema import (
    Codec,
    Defect,
    ExitSchema,
    Union,
    encode_unknown_effect,
    to_codec_json,
)
from pyfect.schema import Exit as ExitOf
from pyfect.schema import Never as NeverSchema
from pyfect.schema import Null as NullSchema
from pyfect.schema import Number as NumberSchema
from pyfect.schema import Unknown as UnknownSchema
from pyfect.schema._data import DefectCodec
from pyfect.scope import Scope
from pyfect.tracer import annotate_current_span
from pyfect.workflow._activity_hook import ActivityHook, RunningActivity
from pyfect.workflow._crypto import make_hash_digest
from pyfect.workflow._result import Result, Suspended
from pyfect.workflow._retrying import RetryingExecution
from pyfect.workflow._seeded_random import Mulberry32
from pyfect.workflow._services import WorkflowEngine, WorkflowInstance
from pyfect.workflow._suspension import suspend as suspend_run
from pyfect.workflow._suspension import wrap_activity_result

T = TypeVar("T")
A_co = TypeVar("A_co", covariant=True)
E_co = TypeVar("E_co", covariant=True)
R_co = TypeVar("R_co", covariant=True)


class _ExactBottom(Protocol[T]):
    def make(self, input: T, /) -> T: ...


class Exactly(Protocol[T]):
    """A schema of exactly ``T`` values. Its ``make`` takes and gives ``T``,
    so ``T`` is fixed by the schema and an effect passed beside it is
    checked against it, whichever argument comes first
    (``research/typing/workflow_2_exact_schemas.py``). Schemas of results
    must need no services; this protocol cannot check that."""

    def __codec__(self) -> _ExactBottom[T]: ...


def codec_of[T](schema: Exactly[T]) -> Codec[T, Any, Never, Never]:
    """The schema as a ``Codec`` (it is one: ``Exactly`` only checks it)."""
    return cast("Codec[T, Any, Never, Never]", schema)


class CurrentAttempt(Reference[int], key="effect/workflow/Activity/CurrentAttempt"):
    """The attempt of the activity running now, from 1 (set by
    ``retry``)."""

    @classmethod
    def default(cls) -> int:
        return 1


type InterruptRetryPolicy = Schedule[Any, Cause[Any], Any, Any]


def _interrupted_at_most_ten_times(meta: ScheduleMetadata[Any, Cause[Any]]) -> bool:
    return meta.attempt <= 10 and meta.input.has_interrupts


_interrupt_backoff: Schedule[Any, Cause[Any]] = min(
    exponential("400 millis", 1.5), spaced("10 seconds")
)

DEFAULT_INTERRUPT_RETRY_POLICY: InterruptRetryPolicy = _interrupt_backoff.while_(
    _interrupted_at_most_ten_times
)
"""Exponential from 400 ms, at most 10 s apart, while the activity was
interrupted, at most 10 times."""


class Activity(
    Effect[A_co, E_co, R_co | WorkflowEngine | WorkflowInstance], Generic[A_co, E_co, R_co]
):
    """A workflow step succeeding with ``A``, failing with ``E`` and needing
    ``R``. Make one with ``make``."""

    __slots__ = (
        "_annotations",
        "_error_schema",
        "_execute",
        "_execute_encoded",
        "_exit_schema",
        "_exit_schema_partial",
        "_name",
        "_options",
        "_run",
        "_success_schema",
    )

    def __init__(
        self,
        *,
        name: str,
        success: Codec[A_co, Any, Never, Never],
        error: Codec[E_co, Any, Never, Never],
        execute: Effect[A_co, E_co, Any],
        interrupt_retry_policy: InterruptRetryPolicy,
        annotations: Context[Any],
    ) -> None:
        self._name = name
        self._success_schema = success
        self._error_schema = error
        self._annotations = annotations
        self._options = (execute, interrupt_retry_policy)
        success_json = to_codec_json(success)
        error_json = to_codec_json(error)
        self._exit_schema: ExitSchema[A_co, E_co, Any, Any, Never, Never] = ExitOf(
            success_json, error_json, Defect()
        )
        self._exit_schema_partial: ExitSchema[A_co, E_co, Any, Any, Never, Never] = ExitOf(
            success_json, error_json, cast("DefectCodec[Never, Never]", UnknownSchema)
        )
        inside = execute.pipe(provide_service(RunningActivity, True))
        without_interrupt = _retry_on_interrupt(name, interrupt_retry_policy, inside)
        self._execute: Effect[A_co, E_co, R_co | Scope | WorkflowEngine | WorkflowInstance] = (
            without_interrupt
        )
        encode_error = encode_unknown_effect(error_json)
        encode_success = encode_unknown_effect(success_json)
        self._execute_encoded: Effect[object, object, Any] = without_interrupt.match_effect(
            on_failure=lambda e: encode_error(e).or_die().flat_map(fail),
            on_success=lambda a: encode_success(a).or_die(),
        )
        self._run = _make_execute(self)

    @property
    def name(self) -> str:
        """The activity's name, unique within its workflow."""
        return self._name

    @property
    def success_schema(self) -> Codec[A_co, Any, Never, Never]:
        """The schema of the activity's success."""
        return self._success_schema

    @property
    def error_schema(self) -> Codec[E_co, Any, Never, Never]:
        """The schema of the activity's failure."""
        return self._error_schema

    @property
    def annotations(self) -> Context[Any]:
        """The activity's annotations."""
        return self._annotations

    @property
    def exit_schema(self) -> ExitSchema[A_co, E_co, Any, Any, Never, Never]:
        """The schema of the activity's recorded exit."""
        return self._exit_schema

    @property
    def exit_schema_partial(self) -> ExitSchema[A_co, E_co, Any, Any, Never, Never]:
        """The exit schema with defects kept as they are."""
        return self._exit_schema_partial

    @property
    def execute(self) -> Effect[A_co, E_co, R_co | Scope | WorkflowEngine | WorkflowInstance]:
        """The activity's effect, retried when interrupted as its policy says."""
        return self._execute

    @property
    def execute_encoded(self) -> Effect[object, object, Any]:
        """``execute`` with its success and failure encoded."""
        return self._execute_encoded

    def __repr__(self) -> str:
        return f"Activity({self.name!r})"

    def _step(self, fiber: Fiber[Any, Any]) -> Step:
        return self._run

    def _with_annotations(self, annotations: Context[Any]) -> Activity[A_co, E_co, R_co]:
        execute, policy = self._options
        return Activity(
            name=self.name,
            success=self.success_schema,
            error=self.error_schema,
            execute=execute,
            interrupt_retry_policy=policy,
            annotations=annotations,
        )

    def annotate[S, X](self, tag: TagLike[S, X], value: S) -> Activity[A_co, E_co, R_co]:
        return self._with_annotations(self.annotations.add(tag, value))

    def annotate_merge(self, annotations: Context[Any]) -> Activity[A_co, E_co, R_co]:
        return self._with_annotations(self.annotations.merge(annotations))


def _retry_on_interrupt[A, E, R](
    name: str, policy: InterruptRetryPolicy, effect: Effect[A, E, R]
) -> Effect[A, E, R | WorkflowInstance]:
    def with_instance(instance: Any) -> Effect[A, E, R]:
        def exhausted(cause: Cause[E]) -> Effect[Never, E]:
            if cause.has_interrupts and not instance.suspended:
                return die(
                    RuntimeError(f'Activity "{name}" interrupted and retry attempts exhausted')
                )
            return fail_cause(cause)

        # A suspension interrupts the body on purpose: it is a suspended
        # result, never retried.
        return (
            effect.sandbox()
            .retry(schedule=policy, while_=lambda _: not instance.suspended)
            .catch_all(exhausted)
        )

    return WorkflowInstance().flat_map(with_instance)


def _make_execute[A, E](activity: Activity[A, E, Any]) -> Effect[A, E, Any]:
    def body() -> Generator[Effect[Any, Any, Any], Any, A]:
        engine = yield from WorkflowEngine()
        instance = yield from WorkflowInstance()
        attempt = yield from CurrentAttempt()
        yield from annotate_current_span({"executionId": instance.execution_id})
        hook = yield from ActivityHook()
        run = engine.activity_execute(activity, attempt)

        def record_failed(result: Result[A, E]) -> None:
            # Before the wait for siblings, which a race can interrupt.
            if isinstance(result, Suspended) and result.failed:
                instance.failed = True

        result = yield from wrap_activity_result(
            (run if hook is None else hook(activity, run)).tap(
                lambda result: sync(lambda: record_failed(result))
            ),
            lambda r: isinstance(r, Suspended),
        )
        if isinstance(result, Suspended):
            return (yield from suspend_run(instance))
        return (yield from from_exit(result.exit))

    return gen(body).with_span(activity.name, capture_stack_trace=False)


# An omitted ``success`` is ``None`` and an omitted ``error`` none, so
# ``execute`` must then succeed with ``None`` / never fail: inferring ``A``
# from ``execute`` alone let ``execute=fx.succeed(5)`` type-check and die
# encoding 5 as ``None``. Each case comes twice: without the first, an
# ``execute`` needing nothing beyond the workflow's own services leaves
# ``R`` unsolved (Unknown, not its default).
@overload
def make(
    *,
    name: str,
    execute: Effect[None, Never, WorkflowEngine | WorkflowInstance | Scope],
    success: None = None,
    error: None = None,
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[None, Never, Never]: ...
@overload
def make[R](
    *,
    name: str,
    execute: Effect[None, Never, R | WorkflowEngine | WorkflowInstance | Scope],
    success: None = None,
    error: None = None,
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[None, Never, R]: ...
@overload
def make[A](
    *,
    name: str,
    execute: Effect[A, Never, WorkflowEngine | WorkflowInstance | Scope],
    success: Exactly[A],
    error: None = None,
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[A, Never, Never]: ...
@overload
def make[A, R](
    *,
    name: str,
    execute: Effect[A, Never, R | WorkflowEngine | WorkflowInstance | Scope],
    success: Exactly[A],
    error: None = None,
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[A, Never, R]: ...
@overload
def make[E](
    *,
    name: str,
    execute: Effect[None, E, WorkflowEngine | WorkflowInstance | Scope],
    success: None = None,
    error: Exactly[E],
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[None, E, Never]: ...
@overload
def make[E, R](
    *,
    name: str,
    execute: Effect[None, E, R | WorkflowEngine | WorkflowInstance | Scope],
    success: None = None,
    error: Exactly[E],
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[None, E, R]: ...
@overload
def make[A, E](
    *,
    name: str,
    execute: Effect[A, E, WorkflowEngine | WorkflowInstance | Scope],
    success: Exactly[A],
    error: Exactly[E],
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[A, E, Never]: ...
@overload
def make[A, E, R](
    *,
    name: str,
    execute: Effect[A, E, R | WorkflowEngine | WorkflowInstance | Scope],
    success: Exactly[A],
    error: Exactly[E],
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[A, E, R]: ...
def make[A = None, E = Never, R = Never](
    *,
    name: str,
    execute: Effect[A, E, R | WorkflowEngine | WorkflowInstance | Scope],
    success: Exactly[A] | None = None,
    error: Exactly[E] | None = None,
    interrupt_retry_policy: InterruptRetryPolicy | None = None,
    annotations: Context[Any] | None = None,
) -> Activity[A, E, R]:
    """An activity named ``name`` (unique within its workflow) running
    ``execute``. ``success`` defaults to ``None`` (Effect's ``Void``),
    ``error`` to none; ``execute`` is checked against them."""
    require_effect(execute, "execute")
    return Activity(
        name=name,
        success=cast("Codec[A, Any, Never, Never]", NullSchema)
        if success is None
        else codec_of(success),
        error=cast("Codec[E, Any, Never, Never]", NeverSchema)
        if error is None
        else codec_of(error),
        execute=execute,
        interrupt_retry_policy=(
            DEFAULT_INTERRUPT_RETRY_POLICY
            if interrupt_retry_policy is None
            else interrupt_retry_policy
        ),
        annotations=Context.empty() if annotations is None else annotations,
    )


class _Retry:
    __slots__ = ("options",)

    def __init__(self, options: dict[str, Any]) -> None:
        self.options = options

    def __call__[A, E, R](self, effect: Effect[A, E, R]) -> Effect[A, E, R]:
        options = self.options

        def with_context(ctx: Context[Any]) -> Effect[A, E, R]:
            attempt = 1
            instance = ctx.get_option(WorkflowInstance)
            execution_id = None if instance is None else instance.value.execution_id

            def next_attempt() -> Effect[A, E, R]:
                nonlocal attempt
                current = attempt
                attempt += 1
                return effect.pipe(provide_service(CurrentAttempt, current))

            return (
                suspend(next_attempt)
                .pipe(provide_service(RetryingExecution, execution_id))
                .retry(**options)
            )

        return context().flat_map(with_context)


class _NamedDurableRetry[EE, RR]:
    __slots__ = ("name", "policy")

    def __init__(self, policy: Schedule[Any, Any, EE, RR], name: str) -> None:
        self.policy = policy
        self.name = name

    def __call__[A, E, R](
        self, effect: Effect[A, E, R]
    ) -> Effect[A, E | EE, R | RR | WorkflowEngine | WorkflowInstance]:
        require_effect(effect, "effect")
        return _retry_durable(effect, self.policy, self.name)


class _ActivityDurableRetry[EE, RR]:
    __slots__ = ("policy",)

    def __init__(self, policy: Schedule[Any, Any, EE, RR]) -> None:
        self.policy = policy

    def __call__[A, E, R](
        self, effect: Activity[A, E, R]
    ) -> Effect[A, E | EE, R | RR | WorkflowEngine | WorkflowInstance]:
        return _retry_durable(effect, self.policy, effect.name)


def _retry_durable(
    effect: Effect[Any, Any, Any], policy: Schedule[Any, Any, Any, Any], name: str
) -> Effect[Any, Any, Any]:
    from pyfect.workflow import durable_clock

    def body() -> Generator[Effect[Any, Any, Any], Any, Any]:
        instance = yield from WorkflowInstance()
        execution_id = instance.execution_id
        # Separate seeds keep draws skipped on replay from shifting later steps.
        step = yield from to_step(policy).pipe(
            provide_service(Random, Mulberry32(f"{execution_id}/Activity.retry/{name}"))
        )
        meta: ScheduleMetadata[Any, Any] = CurrentMetadata.default()
        attempt = 1
        while True:
            exit: Exit[Any, Any] = yield from (
                effect.pipe(provide_service(CurrentAttempt, attempt))
                .pipe(provide_service(CurrentMetadata, meta))
                .pipe(provide_service(RetryingExecution, execution_id))
                .exit()
            )
            if isinstance(exit, Success):
                return exit.value
            found = exit.cause.find_recoverable_error()
            if not isinstance(found, Fail):
                return (yield from fail_cause(found))
            key = f"Activity.retry/{name}/{attempt}"
            # Recorded, so a replay steps the schedule at the times the run did.
            now = yield from make(name=key, success=NumberSchema, execute=current_time_millis())
            decision = step(now, found.error).pipe(
                provide_service(Random, Mulberry32(f"{execution_id}/{key}"))
            )
            next_ = yield from catch_done(decision, lambda _: succeed(None))
            if next_ is None:
                return (yield from fail_cause(exit.cause))
            output, delay = next_
            start = now if meta.attempt == 0 else meta.start
            meta = ScheduleMetadata(
                input=found.error,
                output=output,
                duration=delay,
                attempt=attempt,
                start=start,
                now=now,
                elapsed=now - start,
                elapsed_since_previous=0 if meta.attempt == 0 else now - meta.now,
            )
            yield from durable_clock.sleep(name=key, duration=delay)
            attempt += 1

    return gen(body)


@overload
def retry(
    *,
    times: int | None = None,
    while_: Callable[[Any], bool] | None = None,
    until: Callable[[Any], bool] | None = None,
) -> _Retry: ...
@overload
def retry[EE = Never, RR = Never](
    *,
    schedule: Schedule[Any, Any, EE, RR],
    name: str,
    times: int | None = None,
    while_: Callable[[Any], bool] | None = None,
    until: Callable[[Any], bool] | None = None,
) -> _NamedDurableRetry[EE, RR]: ...
@overload
def retry[EE = Never, RR = Never](
    *,
    schedule: Schedule[Any, Any, EE, RR],
    times: int | None = None,
    while_: Callable[[Any], bool] | None = None,
    until: Callable[[Any], bool] | None = None,
) -> _ActivityDurableRetry[EE, RR]: ...
def retry(
    *,
    schedule: Schedule[Any, Any, Any, Any] | None = None,
    name: str | None = None,
    times: int | None = None,
    while_: Callable[[Any], bool] | None = None,
    until: Callable[[Any], bool] | None = None,
) -> _Retry | _NamedDurableRetry[Any, Any] | _ActivityDurableRetry[Any, Any]:
    """``Effect.retry`` (for ``.pipe``) that sets ``CurrentAttempt`` for each
    attempt, so an activity made inside gets a name and an idempotency key
    per attempt.

    Without ``schedule`` it retries at once. With one, it waits with
    ``durable_clock.sleep``, so a long wait suspends the workflow, and a
    replay steps the schedule at the recorded attempt times with seeded
    randomness. ``name`` identifies the retry within the workflow; it
    defaults to the activity's name, so only an activity may go without.
    Effects in the schedule run again on replay: read the time from its
    metadata, not the clock.

    Under ``workflow.SuspendOnFailure``, a failed attempt goes to the retry
    policy instead of suspending the execution. Once the policy is exhausted
    and the error escapes, the workflow suspends, and ``resume`` replays the
    stored failures: it does not run the effect again. To allow another
    round, handle the failure, wait on a ``durable_deferred``, then run an
    activity with another name."""
    if schedule is None:
        if name is not None:
            raise TypeError("name= goes with schedule=")
        options: dict[str, Any] = {}
        if times is not None:
            options["times"] = times
        if while_ is not None:
            options["while_"] = while_
        if until is not None:
            options["until"] = until
        return _Retry(options)
    policy = from_options(schedule, times, while_, until)
    if name is None:
        return _ActivityDurableRetry(policy)
    return _NamedDurableRetry(policy, name)


def idempotency_key(
    name: str, *, include_attempt: bool = False
) -> Effect[str, Never, WorkflowInstance]:
    """A key unique to the current execution and ``name`` (and the attempt,
    with ``include_attempt``), for idempotent calls to other systems."""

    def body() -> Generator[Effect[Any, Never, Any], Any, str]:
        instance = yield from WorkflowInstance()
        key = instance.execution_id
        if include_attempt:
            attempt = yield from CurrentAttempt()
            key += f"-{attempt}"
        key += f"-{name}"
        return (yield from make_hash_digest(key))

    return gen(body)


def race_all[A, E, R](
    name: str, activities: Sequence[Activity[A, E, R]]
) -> Effect[A, E, R | WorkflowEngine | WorkflowInstance]:
    """Race ``activities`` durably: the first to succeed wins (or the last
    failure), and a replay gets the same winner."""
    from pyfect.workflow import durable_deferred

    if not activities:
        raise ValueError("race_all needs at least one activity")
    return durable_deferred.race_all(
        name=f"Activity/{name}",
        success=Union(*(a.success_schema for a in activities)),
        error=Union(*(a.error_schema for a in activities)),
        effects=activities,
    )


__all__ = [
    "DEFAULT_INTERRUPT_RETRY_POLICY",
    "Activity",
    "CurrentAttempt",
    "Exactly",
    "InterruptRetryPolicy",
    "codec_of",
    "idempotency_key",
    "make",
    "race_all",
    "retry",
]
