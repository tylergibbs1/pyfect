"""PostgreSQL ends the transactions of a runner that stopped answering.

The session of a frozen or partitioned runner stays open, so its transactions
would keep their row locks. ``idle_in_transaction_session_timeout`` has the
server end a session once it has been idle in a transaction for that long."""

from __future__ import annotations

import math
from typing import Final

from pyfect._context_effects import service_option
from pyfect._core import Effect
from pyfect._effect_args import require_effect
from pyfect.clock import sleep
from pyfect.duration import Duration, millis
from pyfect.scope import acquire_use_release
from pyfect.sql.client import SqlClientService
from pyfect.sql.connection import Row
from pyfect.sql.error import SqlError
from pyfect.sql.statement import Statement

_MAX_MILLIS: Final = 2147483647
"""The longest timeout PostgreSQL accepts; ``0`` turns it off."""


class TransactionIdleTimeout:
    """The timeout of the transactions a storage begins on ``sql``: none
    without an ``expiration``, and none on another database.

    Only transactions the storage begins itself get it. ``SET LOCAL`` in a
    savepoint outlives the savepoint, so it would change a caller's
    transaction."""

    __slots__ = ("_millis", "_set", "_sql")

    def __init__(self, sql: SqlClientService, expiration: Duration | None) -> None:
        self._sql = sql
        self._millis = (
            0 if expiration is None else math.ceil(min(expiration.to_millis(), _MAX_MILLIS))
        )
        applies = self._millis > 0 and sql.dialect == "pg" and sql.driver != "pglite"
        # Not ``set_config``: a ``SELECT`` takes a snapshot, after which a handler
        # cannot set its transaction's isolation level.
        self._set: Statement[Row] | None = (
            sql(
                "SET LOCAL idle_in_transaction_session_timeout = {}",
                sql.unsafe(str(self._millis)),
            )
            if applies
            else None
        )

    def _when_outermost[A, E, R](
        self, outermost: Effect[A, E, R], otherwise: Effect[A, E, R]
    ) -> Effect[A, E, R]:
        return service_option(self._sql.transaction_service).flat_map(
            lambda found: outermost if found is not None and found.value.depth == 0 else otherwise
        )

    def first[A](self, statement: Statement[A]) -> Effect[list[A], SqlError]:
        """``statement``, the first of a transaction, setting the timeout in the
        same round trip."""
        if self._set is None:
            return statement
        both = self._sql.batch((self._set, statement)).map(lambda results: results[1])
        return self._when_outermost(both, statement)

    def kept_alive[A, E, R](self, effect: Effect[A, E, R]) -> Effect[A, E | SqlError, R]:
        """``effect``, the body of a transaction: it can be idle for as long as
        it likes while the runner answers, which a statement now and then shows
        the server."""
        require_effect(effect, "effect")
        if self._set is None:
            return effect
        # ``SHOW`` takes no snapshot either. Uninterruptible, as cancelling it
        # could end the session before the commit.
        show = self._sql("SHOW idle_in_transaction_session_timeout").ignore().uninterruptible()
        statements = sleep(millis(self._millis / 3)).and_then(show).forever()
        kept: Effect[A, E | SqlError, R] = self._set.with_tracer_enabled(False).and_then(
            acquire_use_release(
                statements.with_tracer_enabled(False).fork(),
                lambda _: effect,
                lambda fiber, _: fiber.interrupt(),
            )
        )
        return self._when_outermost(kept, effect)


__all__ = ["TransactionIdleTimeout"]
