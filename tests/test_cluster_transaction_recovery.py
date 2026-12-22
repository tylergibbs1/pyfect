"""A ``WithTransaction`` entity request whose storage transaction fails gets one result: its own.

Ports of the "Sharding transaction retries" tests of Effect's ``Sharding.test.ts``
(Effect-TS/effect#11691), over a memory storage that rolls replies back; their docstrings are
the Effect test titles.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict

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
from pyfect.cluster.cluster_schema import Persisted, Uninterruptible, WithTransaction
from pyfect.cluster.entity import Entity, Request
from pyfect.cluster.message_storage import MemoryDriver, MessageStorageService
from pyfect.cluster.reply import ReplyWithContext
from pyfect.latch import Latch
from pyfect.rpc import make as make_rpc
from pyfect.sql.error import DeadlockError, SqlError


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


type Handler = Callable[[str], fx.Effect[str, RetryableError]]
type Override = Callable[[MessageStorageService], MessageStorageService]


def deadlock() -> SqlError:
    return SqlError(reason=DeadlockError(cause="deadlock"))


def record_attempt(calls: list[str], failures: float) -> Handler:
    """Records an attempt, dying with a deadlock for the first ``failures`` attempts."""

    def run(id: str) -> fx.Effect[str]:
        calls.append(id)
        return fx.die(deadlock()) if len(calls) <= failures else fx.succeed(id)

    return lambda id: fx.suspend(lambda: run(id))


def entity_layer(handler: Handler, builds: list[None] | None = None) -> fx.Layer[Any, Any, Any]:
    @fx.gen
    def build():
        yield from fx.void
        if builds is not None:
            builds.append(None)

        def run(request: Request[IdPayload]) -> fx.Effect[str, RetryableError]:
            return handler(request.payload["id"])

        return TransactionEntity.handlers().handle(TransactionEntity.run)(run)

    return TransactionEntity.to_layer_effect(build, disable_fatal_defects=True)


def transaction_sharding(
    entity: fx.Layer[Any, Any, Any],
    override: Override = lambda storage: storage,
    wrap: TransactionWrap = lambda transaction, _attempt: transaction,
) -> fx.Layer[Any]:
    return (
        entity.pipe(fx.layer.provide_merge(sharding.layer))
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
