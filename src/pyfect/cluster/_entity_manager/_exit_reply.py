"""Storing a request's final reply (the exit branch of Effect's
``entityManager`` ``onFromServer``). A persisted reply is stored only while
this runner still owns the request's shard; a fenced reply is abandoned for
the shard's owner. A save that fails is tried again until storage answers,
unless it landed anyway: the request is then completed from storage. With a
transaction, a success is saved once, inside it, and the request settles
when the transaction ends."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from pyfect import cause as Cause
from pyfect import exit as Exit
from pyfect._core import Effect
from pyfect._fiber import Fiber
from pyfect.cluster.cluster_error import EntityNotAssignedToRunner, PersistenceError
from pyfect.cluster.reply import WithExit
from pyfect.cluster.snowflake import Snowflake
from pyfect.effect import die, fail, gen, succeed, suspend, sync, with_fiber
from pyfect.logger import log_debug
from pyfect.scope import fork_in
from pyfect.sql.error import SqlError, UnknownError, is_sql_error

from ._core import retry_respond
from ._state import RequestEntry

if TYPE_CHECKING:
    from ._activation import _Activation

_VOID: Effect[None] = succeed(None)


def _database_errors(cause: Cause.Cause[Any]) -> list[SqlError]:
    """The ``SqlError`` defects of ``cause``, also as storage reports them;
    none when it holds anything else."""
    errors: list[SqlError] = []
    for reason in cause.reasons:
        defect = reason.defect if isinstance(reason, Cause.Die) else None
        error = defect.cause if isinstance(defect, PersistenceError) else defect
        if not is_sql_error(error):
            return []
        errors.append(error)
    return errors


def is_transient(cause: Cause.Cause[Any]) -> bool:
    """Whether ``cause`` holds only retryable ``SqlError`` defects, such as
    a deadlock."""
    errors = _database_errors(cause)
    return bool(errors) and all(error.is_retryable for error in errors)


def _is_transient_or_unknown(cause: Cause.Cause[Any]) -> bool:
    """``is_transient``, or errors of no known kind: MySQL, SQL Server and a
    PostgreSQL shutdown report a lost connection as one."""
    errors = _database_errors(cause)
    return bool(errors) and all(
        error.is_retryable or isinstance(error.reason, UnknownError) for error in errors
    )


def _is_exit(reply: object) -> bool:
    if isinstance(reply, dict):
        return cast("dict[str, object]", reply).get("_tag") == "WithExit"
    return isinstance(reply, WithExit)


def _new_dies(outcome: Cause.Cause[Any], exit: Exit.Failure[Any]) -> bool:
    """Whether ``outcome`` holds a defect ``exit`` does not (a transaction
    wrapper can add defects, not typed errors; interrupts may repeat)."""
    known = [r.defect for r in exit.cause.reasons if isinstance(r, Cause.Die)]
    return any(
        isinstance(reason, Cause.Die) and not any(d is reason.defect for d in known)
        for reason in outcome.reasons
    )


@dataclass(eq=False, slots=True, kw_only=True)
class ExitReply:
    activation: _Activation
    request: RequestEntry
    exit: Exit.Exit[Any, Any]
    persisted: bool
    restart_from: Callable[[Cause.Cause[Any]], Effect[None]]
    """Rebuild the entity's handlers, which replays its requests."""
    rerun: Callable[[RequestEntry], Effect[None]]
    """Run this request alone again, after a backoff."""
    fenced: bool = False
    """Set once ownership was not confirmed, so the reply was not stored."""

    @property
    def _request_id(self) -> Snowflake:
        return self.request.message.envelope.request_id

    @property
    def _disable_fatal_defects(self) -> bool:
        return self.activation.core.options.disable_fatal_defects

    def run(self) -> Effect[None]:
        """Store the reply, now or when the request's transaction settles."""
        transaction = self.request.transaction
        exit = self.exit
        if not self.persisted:
            reply = retry_respond(4, self._write(exit)).and_then(self._complete()).or_die()
            if transaction is None or isinstance(exit, Exit.Success):
                return reply
            transaction.settle = lambda _: reply
            return _VOID
        if transaction is None:
            return self._respond(exit)
        if isinstance(exit, Exit.Success):
            transaction.settle = self._settle_success
            # Saved once: a failed save can abort the transaction, and a retry
            # could then store a success without the handler's writes.
            return self._save(exit).or_die()
        failure = exit
        transaction.settle = lambda outcome: self._settle_failure(failure, outcome)
        return _VOID

    def _write(self, exit: Exit.Exit[Any, Any]) -> Effect[None, Any]:
        snowflakes = self.activation.core.snowflakes

        def write() -> Effect[None, Any]:
            reply = WithExit(request_id=self._request_id, id=snowflakes.next_unsafe(), exit=exit)
            return self.request.message.respond(reply)

        return suspend(write)

    def _save(self, exit: Exit.Exit[Any, Any]) -> Effect[None, Any]:
        """Stores ``exit``, unless this runner lost the shard: it must not
        decide the stored result."""
        activation = self.activation

        def fence(owned: bool) -> Effect[None, Any]:
            if owned:
                return self._write(exit)
            self.fenced = True
            return activation.not_assigned()

        return activation.core.options.is_shard_owned(activation.address.shard_id).flat_map(fence)

    def _respond(self, exit: Exit.Exit[Any, Any]) -> Effect[None]:
        """Stores ``exit``, however long storage is unavailable, and
        completes the request. An entity that retires still tries once; only
        waiting for storage ends with it."""
        activation = self.activation

        def saved() -> Effect[bool, Any]:
            def failed(error: object) -> Effect[bool, Any]:
                return succeed(False) if isinstance(error, PersistenceError) else fail(error)

            return self._save(exit).as_(True).catch_all(failed)

        @gen
        def recover():
            # A failed save can have been stored, as when the COMMIT
            # acknowledgement is lost.
            while not (yield from self._read_stored_exit()):
                yield from activation.restart_delay()
                # Shutdown or a shard release can begin during the delay,
                # while the shard's lock is still held.
                yield from activation.require_owner()
                if (yield from saved()):
                    return self._complete()
            return self._complete_from_storage()

        def settle(done: bool) -> Effect[Effect[None], Any]:
            return succeed(self._complete()) if done else activation.until_retired(recover)

        def failed(error: object) -> Effect[None]:
            return self._abandon() if isinstance(error, EntityNotAssignedToRunner) else die(error)

        return (
            saved()
            .flat_map(settle)
            .match_effect(on_failure=failed, on_success=lambda complete: complete)
        )

    def _settle_success(self, outcome: Exit.Exit[Any, Any]) -> Effect[None]:
        """The transaction that saved the success ended."""
        if isinstance(outcome, Exit.Success):
            return self._complete()
        # A rejected save failed the transaction, rolling back the handler's
        # writes; the request is left for the owner.
        if self.fenced:
            return self._abandon()
        cause = outcome.cause

        def decide(stored: bool) -> Effect[None]:
            # The commit can succeed despite the error.
            if stored:
                return self._complete_from_storage()
            # What the handler changed in memory outlives the rollback, so
            # the entity is rebuilt unless its defects are not fatal.
            if not self._disable_fatal_defects:
                return self.restart_from(cause)
            if _is_transient_or_unknown(cause):
                return self.rerun(self.request)
            # Writes were rolled back, so the handler's success is not the
            # reply; a broken constraint would fail every run.
            return self._respond(Exit.die(cause.squash()))

        stored = self.activation.until_retired(self._read_stored_exit())
        return stored.match_effect(on_failure=lambda _: self._abandon(), on_success=decide)

    def _settle_failure(
        self, exit: Exit.Failure[Any], outcome: Exit.Exit[Any, Any]
    ) -> Effect[None]:
        """The transaction of a failed request ended. A failed rollback adds
        a defect to its outcome without committing anything."""
        if isinstance(outcome, Exit.Failure):
            rollback_failed = _new_dies(outcome.cause, exit)
            # A transient storage failure is not the request's result, and
            # neither is a lost connection, on which the rollback fails too.
            # An interrupt that the transaction adds is not dropped.
            unsettled = is_transient(exit.cause) or (
                rollback_failed and _is_transient_or_unknown(exit.cause)
            )
            if unsettled and not outcome.cause.has_interrupts:
                return self.rerun(self.request)
            if rollback_failed and not self._disable_fatal_defects:
                return self.restart_from(outcome.cause)
        return self._respond(exit)

    def _read_stored_exit(self) -> Effect[bool, EntityNotAssignedToRunner]:
        """Whether storage holds the request's exit, asked until it answers:
        only a read that succeeds proves that no reply was stored."""
        activation = self.activation
        storage = activation.core.storage

        def found(replies: list[Any]) -> bool | None:
            return any(map(_is_exit, replies))

        def unread(_: Cause.Cause[Any]) -> Effect[bool | None]:
            return succeed(None)

        @gen
        def read():
            while True:
                yield from activation.require_owner()
                replies = storage.replies_for_unfiltered([self._request_id])
                stored = yield from replies.map(found).catch_cause(unread)
                if stored is not None:
                    return stored
                yield from activation.restart_delay()

        return read

    def _complete(self) -> Effect[None]:
        activation = self.activation

        def run() -> None:
            activation.restart_step = None
            if activation.core.storage_enabled:
                activation.core.processed_request_ids.add(self._request_id)
            activation.remove_active_request(self._request_id)

        return sync(run)

    def _complete_from_storage(self) -> Effect[None]:
        """Completes a request whose reply is already stored, letting callers
        read it instead of waiting on a handler that will never be resumed."""
        storage = self.activation.core.storage
        return self._complete().and_then(storage.unregister_reply_handler(self._request_id))

    def _abandon(self) -> Effect[None]:
        """Leave the request for the shard's owner and let local callers
        re-route. The claim is released once this fiber exits: the RPC server
        drops a redelivery that arrives while it still tracks the request."""
        core = self.activation.core
        storage = core.storage
        request_id = self._request_id

        def run(fiber: Fiber[Any, Any]) -> Effect[None]:
            self.activation.remove_active_request(request_id)
            release = fiber.await_exit().and_then(storage.reset_requests([request_id]).ignore())
            return (
                log_debug("Abandoning a request this runner can no longer serve")
                .and_then(storage.unregister_reply_handler(request_id))
                .and_then(fork_in(release, core.manager_scope))
                .as_void()
            )

        return with_fiber(run)


__all__ = ["ExitReply", "is_transient"]
