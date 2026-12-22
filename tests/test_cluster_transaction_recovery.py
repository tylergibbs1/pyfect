"""A ``WithTransaction`` entity request whose storage transaction fails gets one result: its own.

Ports of the "Sharding transaction retries" tests of Effect's ``Sharding.test.ts``
(Effect-TS/effect#11691 and #11708), over a memory storage that rolls replies back; their
docstrings are the Effect test titles. ``tests/oracle/test_cluster_transaction_faults.py`` makes
the faults on real databases.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

import pytest
from oracle._sharding_fixtures import (
    TransactionWrap,
    patched,
    rollback_memory_storage,
    test_config,
    update_storage,
)

import pyfect as fx
from pyfect import cause as Cause
from pyfect import exit as Exit
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import runner_health, runner_storage, runners, sharding
from pyfect.cluster.cluster_error import PersistenceError
from pyfect.cluster.cluster_schema import Persisted, Uninterruptible, WithTransaction
from pyfect.cluster.entity import Entity, Request
from pyfect.cluster.message_storage import (
    MemoryDriver,
    MemoryTransaction,
    MessageStorageService,
)
from pyfect.cluster.reply import ReplyWithContext
from pyfect.cluster.runner_address import RunnerAddress
from pyfect.cluster.runner_storage import RunnerStorage, RunnerStorageService
from pyfect.cluster.snowflake import Snowflake
from pyfect.latch import Latch
from pyfect.rpc import make as make_rpc
from pyfect.scope import make as make_scope
from pyfect.sql.error import ConstraintError, DeadlockError, SqlError, UnknownError


class RetryableError(S.TaggedError):
    """Marked retryable, but not a ``SqlError``."""

    @property
    def is_retryable(self) -> bool:
        return True


class IdPayload(TypedDict):
    id: str


class TransactionEntity(Entity, type="TransactionRetry"):
    run = (
        make_rpc("run", payload=S.Struct(IdPayload), success=S.String, error=RetryableError)
        .annotate(Persisted, True)
        .annotate(WithTransaction, True)
    )


class PinnedEntity(Entity, type="PinnedTransaction"):
    run = (
        make_rpc("run", success=S.String)
        .annotate(Persisted, True)
        .annotate(WithTransaction, True)
        .annotate(Uninterruptible, "server")
    )


class Once:
    """A fault made the first time it is asked for."""

    def __init__(self) -> None:
        self.done = False

    def first(self) -> bool:
        done, self.done = self.done, True
        return not done


type Handler = Callable[[str], fx.Effect[str, RetryableError]]
type Override = Callable[[MessageStorageService], MessageStorageService]


DEADLOCK = SqlError(reason=DeadlockError(cause="deadlock"))
UNKNOWN = SqlError(reason=UnknownError(cause="current transaction is aborted"))
CONSTRAINT = SqlError(reason=ConstraintError(cause="violates a deferred foreign key"))


def record_attempt(calls: list[str], failures: float) -> Handler:
    """Records an attempt, dying with a deadlock for the first ``failures`` attempts."""

    def run(id: str) -> fx.Effect[str]:
        calls.append(id)
        return fx.die(DEADLOCK) if len(calls) <= failures else fx.succeed(id)

    return lambda id: fx.suspend(lambda: run(id))


def run_or_fail(calls: list[str]) -> Handler:
    """Records an attempt, failing with a typed error for the id ``typed``."""

    def run(id: str) -> fx.Effect[str, RetryableError]:
        calls.append(id)
        return fx.fail(RetryableError()) if id == "typed" else fx.succeed(id)

    return lambda id: fx.suspend(lambda: run(id))


def entity_layer(
    handler: Handler,
    builds: list[None] | None = None,
    *,
    disable_fatal_defects: bool = True,
    defect_retry_policy: fx.Schedule[Any] | None = None,
) -> fx.Layer[Any, Any, Any]:
    @fx.gen
    def build():
        yield from fx.void
        if builds is not None:
            builds.append(None)

        def run(request: Request[IdPayload]) -> fx.Effect[str, RetryableError]:
            return handler(request.payload["id"])

        return TransactionEntity.handlers().handle(TransactionEntity.run)(run)

    return TransactionEntity.to_layer_effect(
        build,
        disable_fatal_defects=disable_fatal_defects,
        defect_retry_policy=defect_retry_policy,
    )


def transaction_sharding(
    entity: fx.Layer[Any, Any, Any],
    override: Override = lambda storage: storage,
    wrap: TransactionWrap = lambda transaction, _attempt: transaction,
    runner_override: Callable[[RunnerStorageService], RunnerStorageService] = lambda found: found,
) -> fx.Layer[Any]:
    runner_layer = fx.layer.effect(RunnerStorage, RunnerStorage().map(runner_override))
    return (
        entity.pipe(fx.layer.provide_merge(sharding.layer))
        .pipe(fx.layer.provide(runner_layer))
        .pipe(fx.layer.provide(runner_storage.layer_memory))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide(update_storage(override)))
        .pipe(fx.layer.provide_merge(rollback_memory_storage(wrap)))
        .pipe(fx.layer.provide(test_config))
    )


@fx.fn
def advance_until[A, E, R](effect: fx.Effect[A, E, R]) -> fx.Gen[A, E, R]:
    """``effect``'s result, moving the test clock until it has one."""
    fiber = yield from effect.fork()
    for _ in range(120):
        if fiber.poll_unsafe() is not None:
            return (yield from fiber.join())
        yield from testing.adjust("500 millis")
    pytest.fail("no result after a minute")


@testing.effect
def test_runs_only_the_request_again_after_a_transient_defect():
    """runs only the request again after a transient defect"""
    calls: list[str] = []
    builds: list[None] = []

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        assert (yield from advance_until(client.run({"id": "flaky"}))) == "flaky"
        assert calls == ["flaky", "flaky", "flaky"]
        assert len(builds) == 1

    entity = entity_layer(record_attempt(calls, 2), builds)
    yield from body.pipe(fx.provide(transaction_sharding(entity)))


@testing.effect
def test_saves_other_failures_as_the_reply_without_running_the_request_again():
    """saves other failures as the reply without running the request again"""
    calls: list[str] = []

    def handler(id: str) -> fx.Effect[str, RetryableError]:
        # Only a retryable ``SqlError`` defect runs the request again, not a typed failure or
        # another error marked retryable.
        calls.append(id)
        return fx.fail(RetryableError()) if id == "typed" else fx.die(RetryableError())

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        exit = yield from advance_until(client.run({"id": "defect"}).exit())
        assert isinstance(exit, Exit.Failure)
        assert exit.cause.has_dies
        typed = yield from advance_until(client.run({"id": "typed"}).flip())
        assert isinstance(typed, RetryableError)
        assert calls == ["defect", "typed"]

    yield from body.pipe(fx.provide(transaction_sharding(entity_layer(handler))))


@testing.effect
def test_saves_a_client_interrupt_that_arrives_during_the_backoff():
    """saves a client interrupt that arrives during the backoff"""
    calls: list[str] = []
    saving = Latch()

    def slow_saves(storage: MessageStorageService) -> MessageStorageService:
        def save_reply(reply: ReplyWithContext) -> fx.Effect[None, Any]:
            return saving.wait().and_then(storage.save_reply(reply))

        return patched(storage, save_reply=save_reply)

    @fx.gen
    def body():
        encoded = (yield from MemoryDriver()).encoded
        client = (yield from TransactionEntity.client())("1")
        fiber = yield from client.run({"id": "flaky"}).fork()
        yield from testing.adjust("1 millis")
        assert len(calls) == 1
        yield from fiber.interrupt().fork()
        # The backoff ends while the interrupt is still being saved.
        yield from testing.adjust("1 minute")
        assert len(encoded.reply_ids) == 0
        yield from saving.open()
        yield from testing.adjust("1 minute")
        assert len(encoded.reply_ids) == 1
        assert len(calls) == 1

    entity = entity_layer(record_attempt(calls, float("inf")))
    yield from body.pipe(fx.provide(transaction_sharding(entity, slow_saves)))


@testing.effect
def test_saves_the_defect_when_the_transaction_adds_an_interrupt():
    """saves the defect when the transaction adds an interrupt"""
    calls: list[str] = []

    def interrupting(storage: MessageStorageService) -> MessageStorageService:
        def with_transaction(effect: fx.Effect[Any, Any, Any]) -> fx.Effect[Any, Any, Any]:
            return storage.with_transaction(effect).catch_cause(
                lambda cause: fx.fail_cause(cause + Cause.interrupt())
            )

        return patched(storage, with_transaction=with_transaction)

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        exit = yield from advance_until(client.run({"id": "flaky"}).exit())
        assert isinstance(exit, Exit.Failure)
        assert exit.cause.has_dies
        assert len(calls) == 1

    entity = entity_layer(record_attempt(calls, float("inf")))
    yield from body.pipe(fx.provide(transaction_sharding(entity, interrupting)))


@dataclass(frozen=True)
class FailedStage:
    """One request whose transaction fails once, at ``stage``."""

    stage: Literal["BEGIN", "COMMIT", "COMMIT ack", "save", "ROLLBACK"]
    error: SqlError
    disable_fatal_defects: bool
    id: str
    result: str
    calls: int
    builds: int

    def __str__(self) -> str:
        error = type(self.error.reason).__name__.removesuffix("Error").lower()
        return f"{self.stage}, {error}, disable_fatal_defects={self.disable_fatal_defects}"


FAILED_STAGES = [
    FailedStage("BEGIN", DEADLOCK, False, "ok", "ok", calls=1, builds=1),
    FailedStage("BEGIN", UNKNOWN, False, "ok", "ok", calls=1, builds=2),
    FailedStage("BEGIN", UNKNOWN, True, "ok", "Die", calls=0, builds=1),
    # pyfect: Effect replies with the defect, but the drivers report a connection lost during
    # COMMIT as an unknown error, and a request has always run again after a failed commit.
    FailedStage("COMMIT", UNKNOWN, True, "ok", "ok", calls=2, builds=1),
    # Every run would fail the same way.
    FailedStage("COMMIT", CONSTRAINT, True, "ok", "Die", calls=1, builds=1),
    # The commit lands; its acknowledgement and the first reply lookup fail.
    FailedStage("COMMIT ack", DEADLOCK, True, "ok", "ok", calls=1, builds=1),
    FailedStage("save", DEADLOCK, True, "ok", "ok", calls=2, builds=1),
    FailedStage("ROLLBACK", UNKNOWN, True, "typed", "Fail", calls=1, builds=1),
]


@pytest.mark.parametrize("failed", FAILED_STAGES, ids=str)
@testing.effect
def test_settles_a_failed_transaction_stage(failed: FailedStage):
    """settles a failed $stage ($error, disableFatalDefects: $disableFatalDefects)"""
    stage, error = failed.stage, failed.error
    handled: list[str] = []
    builds: list[None] = []
    acknowledgement, save, lookup = Once(), Once(), Once()

    def wrap(transaction: fx.Effect[Any, Any, Any], attempt: int) -> fx.Effect[Any, Any, Any]:
        if attempt > 1:
            return transaction
        match stage:
            case "BEGIN":
                return fx.die(error)
            case "COMMIT":
                return transaction.and_then(fx.die(error))
            case "ROLLBACK":
                return transaction.catch_cause(lambda _: fx.die(error))
            case _:
                return transaction

    def failing(storage: MessageStorageService) -> MessageStorageService:
        persistence_error = fx.fail(PersistenceError(cause=error))

        def save_reply(reply: ReplyWithContext) -> fx.Effect[None, Any]:
            def run(in_transaction: bool) -> fx.Effect[None, Any]:
                if stage == "save" and in_transaction and save.first():
                    return persistence_error
                return storage.save_reply(reply)

            return MemoryTransaction().flat_map(run)

        def with_transaction(effect: fx.Effect[Any, Any, Any]) -> fx.Effect[Any, Any, Any]:
            def committed(_: object) -> fx.Effect[None]:
                lost = stage == "COMMIT ack" and acknowledgement.first()
                return fx.die(error) if lost else fx.void

            return storage.with_transaction(effect).tap(committed)

        def replies_for_unfiltered(ids: Iterable[Snowflake]) -> fx.Effect[list[Any], Any]:
            if stage == "COMMIT ack" and acknowledgement.done and lookup.first():
                return persistence_error
            return storage.replies_for_unfiltered(ids)

        return patched(
            storage,
            save_reply=save_reply,
            with_transaction=with_transaction,
            replies_for_unfiltered=replies_for_unfiltered,
        )

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        exit = yield from advance_until(client.run({"id": failed.id}).exit())
        result = (
            exit.value
            if isinstance(exit, Exit.Success)
            else ",".join(type(reason).__name__ for reason in exit.cause.reasons)
        )
        assert (result, len(handled), len(builds)) == (failed.result, failed.calls, failed.builds)

    entity = entity_layer(
        run_or_fail(handled),
        builds,
        disable_fatal_defects=failed.disable_fatal_defects,
        defect_retry_policy=fx.schedule.spaced("1 millis"),
    )
    yield from body.pipe(fx.provide(transaction_sharding(entity, failing, wrap)))


@testing.effect
def test_a_handler_that_loses_its_connection_runs_again():
    """pyfect: the drivers report a lost connection as an unknown error, which Effect replies
    with. The rollback fails on that connection too, which tells it from the handler's result."""
    calls: list[str] = []
    builds: list[None] = []

    def handler(id: str) -> fx.Effect[str]:
        def run() -> fx.Effect[str]:
            calls.append(id)
            return fx.die(UNKNOWN) if len(calls) == 1 else fx.succeed("moved")

        return fx.suspend(run)

    def wrap(transaction: fx.Effect[Any, Any, Any], attempt: int) -> fx.Effect[Any, Any, Any]:
        rollback_failed = fx.die(SqlError(reason=UnknownError(cause="connection closed")))
        return transaction.on_error(lambda _: rollback_failed) if attempt == 1 else transaction

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        assert (yield from advance_until(client.run({"id": "a"}))) == "moved"
        assert (len(calls), len(builds)) == (2, 1)

    yield from body.pipe(fx.provide(transaction_sharding(entity_layer(handler, builds), wrap=wrap)))


@testing.effect
def test_keeps_saving_a_reply_until_storage_recovers():
    """keeps saving a reply until storage recovers"""
    handled: list[str] = []
    saves: list[None] = []
    interrupted = Once()

    def failing_over(storage: MessageStorageService) -> MessageStorageService:
        def save_reply(reply: ReplyWithContext) -> fx.Effect[None, Any]:
            saves.append(None)
            if len(saves) < 10:
                return fx.fail(PersistenceError(cause="failover"))
            return storage.save_reply(reply)

        def replies_for_unfiltered(ids: Iterable[Snowflake]) -> fx.Effect[list[Any], Any]:
            if len(saves) == 1 and interrupted.first():
                return fx.interrupt()
            return storage.replies_for_unfiltered(ids)

        return patched(
            storage, save_reply=save_reply, replies_for_unfiltered=replies_for_unfiltered
        )

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        error = yield from advance_until(client.run({"id": "typed"}).flip())
        assert isinstance(error, RetryableError)
        assert handled == ["typed"]

    entity = entity_layer(run_or_fail(handled), defect_retry_policy=fx.schedule.spaced("1 millis"))
    yield from body.pipe(fx.provide(transaction_sharding(entity, failing_over)))


@testing.effect
def test_stops_saving_a_reply_once_the_entity_shuts_down():
    """stops saving a reply once the entity shuts down"""
    failed = Latch()

    def stalling(storage: MessageStorageService) -> MessageStorageService:
        def save_reply(_: ReplyWithContext) -> fx.Effect[None, Any]:
            return failed.open().and_then(fx.fail(PersistenceError(cause="failover")))

        def replies_for_unfiltered(ids: Iterable[Snowflake]) -> fx.Effect[list[Any], Any]:
            return fx.never if failed.is_open() else storage.replies_for_unfiltered(ids)

        return patched(
            storage, save_reply=save_reply, replies_for_unfiltered=replies_for_unfiltered
        )

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        yield from client.run({"id": "typed"}).fork()
        yield from advance_until(failed.wait())

    layer = transaction_sharding(entity_layer(run_or_fail([])), stalling)
    yield from advance_until(body.pipe(fx.provide(layer)))


@testing.effect
def test_stops_saving_a_reply_when_shutdown_starts_during_the_retry_delay():
    """stops saving a reply when shutdown starts during the retry delay"""
    failed, unregistered = Latch(), Latch()
    saves: list[None] = []

    def failing(storage: MessageStorageService) -> MessageStorageService:
        def save_reply(_: ReplyWithContext) -> fx.Effect[None, Any]:
            saves.append(None)
            return failed.open().and_then(fx.fail(PersistenceError(cause="failover")))

        return patched(storage, save_reply=save_reply)

    def held_locks(storage: RunnerStorageService) -> RunnerStorageService:
        """Keeps the shard locks held during shutdown."""

        def unregister(address: RunnerAddress) -> fx.Effect[None, Any]:
            return unregistered.wait().and_then(storage.unregister(address))

        return patched(storage, unregister=unregister)

    entity = entity_layer(run_or_fail([]), defect_retry_policy=fx.schedule.spaced("1 second"))
    scope = yield from make_scope()
    services = yield from transaction_sharding(
        entity, failing, runner_override=held_locks
    ).build_with_scope(scope)
    client = (yield from TransactionEntity.client().pipe(fx.provide(services)))("1")
    yield from client.run({"id": "typed"}).pipe(fx.provide(services)).fork()
    yield from advance_until(failed.wait())

    shutdown = yield from scope.close(Exit.succeed(None)).fork(start_immediately=True)
    yield from testing.adjust("2 seconds")
    assert len(saves) == 1
    yield from unregistered.open()
    yield from advance_until(shutdown.join())


@testing.effect
def test_an_interrupt_answers_a_request_whose_transaction_failed_to_begin_before_a_rebuild():
    """The failure to begin belongs to the run it ended: the interrupt that answers the request
    after the entity was rebuilt does not run it again."""
    beginning, fail_begin, rebuilding, rebuild = Latch(), Latch(), Latch(), Latch()
    calls: list[str] = []
    builds: list[None] = []

    def wrap(transaction: fx.Effect[Any, Any, Any], attempt: int) -> fx.Effect[Any, Any, Any]:
        if attempt > 1:
            return transaction
        return beginning.open().and_then(fail_begin.wait()).and_then(fx.die(DEADLOCK))

    def run(request: Request[IdPayload]) -> fx.Effect[str]:
        def handle() -> fx.Effect[str]:
            calls.append(request.payload["id"])
            return fx.die("boom") if calls == ["other"] else fx.succeed("done")

        return fx.suspend(handle)

    @fx.gen
    def build():
        builds.append(None)
        if len(builds) == 2:
            yield from rebuilding.open()
            yield from rebuild.wait()
        return TransactionEntity.handlers().handle(TransactionEntity.run)(run)

    @fx.gen
    def body():
        client = (yield from TransactionEntity.client())("1")
        cancelled = yield from client.run({"id": "cancelled"}).fork()
        yield from advance_until(beginning.wait())
        # The other request's defect has the entity rebuilt while the first one's BEGIN is pending.
        other = yield from client.run({"id": "other"}).fork()
        yield from testing.adjust("1 second")
        yield from fail_begin.open()
        yield from advance_until(rebuilding.wait())
        stopped = yield from cancelled.interrupt().fork()
        yield from testing.adjust("1 minute")
        yield from rebuild.open()
        assert (yield from advance_until(other.join())) == "done"
        yield from advance_until(stopped.join())
        yield from testing.adjust("1 minute")
        assert calls == ["other", "other"]

    entity: fx.Layer[Any, Any, Any] = TransactionEntity.to_layer_effect(
        build, concurrency="unbounded"
    )
    yield from body.pipe(fx.provide(transaction_sharding(entity, wrap=wrap)))


def slow_end(transaction: fx.Effect[Any, Any, Any], _attempt: int) -> fx.Effect[Any, Any, Any]:
    """The transaction ends a few turns of the scheduler later, as a database's does."""
    return transaction.on_exit(lambda _: fx.yield_now().repeat(times=5))


@testing.effect
def test_an_uninterruptible_request_runs_again_once_its_transaction_has_ended():
    """An interrupted request of an ``Uninterruptible`` RPC runs again, not while its first run
    still rolls back, when the server would drop it."""
    calls: list[None] = []

    def run(_: Request[None]) -> fx.Effect[str]:
        calls.append(None)
        return fx.interrupt() if len(calls) == 1 else fx.succeed("done")

    @fx.gen
    def body():
        client = (yield from PinnedEntity.client())("1")
        assert (yield from advance_until(client.run())) == "done"
        assert len(calls) == 2

    entity = PinnedEntity.to_layer(PinnedEntity.handlers().handle(PinnedEntity.run)(run))
    yield from body.pipe(fx.provide(transaction_sharding(entity, wrap=slow_end)))
