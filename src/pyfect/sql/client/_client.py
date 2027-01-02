"""The ``SqlClient`` service (Effect's ``effect/sql/SqlClient``)."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import copy as copy_module
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, Never, Protocol, Self, TypedDict, cast, overload

from pyfect._core import Effect, _Succeed, _WithFiber
from pyfect._effect_args import require_effect
from pyfect._primitives import Restore
from pyfect.context import Tag
from pyfect.effect import fail
from pyfect.errors import Done
from pyfect.queue import Dequeue
from pyfect.reactivity import Keys, Reactivity, ReactivityService
from pyfect.scope import CloseableScope, Scope, add_finalizer, provide
from pyfect.sql.client._transaction import (
    TransactionConnection,
    TransactionLevel,
    TransactionOptions,
    WithTransaction,
    _transaction_ended,
    active_transaction_connection,
    make_after_commit,
    transaction_connection,
)
from pyfect.sql.connection import Acquirer, Borrower, Connection, TransformRows
from pyfect.sql.error import SqlError
from pyfect.sql.statement import Compiler, Constructor, SpanAttributes, Statement
from pyfect.sql.statement._statement import execute_batch

if TYPE_CHECKING:
    from pyfect._fiber import Fiber
    from pyfect.stream import Stream


class ReactiveQueue(Protocol):
    """A driver's own ``reactive_mailbox``."""

    def __call__[A, E, R](
        self, keys: Keys, effect: Effect[A, E, R], /
    ) -> Effect[Dequeue[A, E | Done], Never, R | Scope]: ...


class ClientFields(TypedDict):
    """The arguments of ``SqlClientService``."""

    acquirer: Acquirer
    compiler: Compiler
    span_attributes: SpanAttributes
    transform_rows: TransformRows | None
    borrower: Borrower | None
    driver: str
    reserve: Acquirer
    transaction_service: type[TransactionConnection]
    with_transaction: WithTransaction
    after_commit: Callable[[Effect[None, Never, Any]], Effect[None]]
    reactivity: ReactivityService
    reactive_queue: ReactiveQueue | None


class SqlClientService(Constructor):
    """A database client: a statement constructor (call it with SQL; see
    ``Constructor``) with transactions and reactive queries."""

    __slots__ = (
        "_after_commit",
        "_reactive_queue",
        "_reactivity",
        "_reserve",
        "_with_transaction",
        "driver",
        "transaction_service",
    )

    driver: str
    """The driver that made the client, such as ``"sqlite"``. Unlike the
    dialect, it tells apart drivers of the same SQL."""

    transaction_service: type[TransactionConnection]
    """The tag of this client's open transaction."""

    def __init__(
        self,
        *,
        acquirer: Acquirer,
        compiler: Compiler,
        span_attributes: SpanAttributes,
        transform_rows: TransformRows | None,
        borrower: Borrower | None,
        driver: str,
        reserve: Acquirer,
        transaction_service: type[TransactionConnection],
        with_transaction: WithTransaction,
        after_commit: Callable[[Effect[None, Never, Any]], Effect[None]],
        reactivity: ReactivityService,
        reactive_queue: ReactiveQueue | None,
    ) -> None:
        super().__init__(acquirer, compiler, span_attributes, transform_rows, borrower)
        self.driver = driver
        self._reserve = reserve
        self.transaction_service = transaction_service
        self._with_transaction = with_transaction
        self._after_commit = after_commit
        self._reactivity = reactivity
        self._reactive_queue = reactive_queue

    @property
    def reserve(self) -> Acquirer:
        """Leases a connection of its own (the driver's transaction
        acquirer, never the open transaction's connection) until the
        current scope closes, or the client's scope if that closes first;
        the driver then closes the connection, and a later statement on it
        fails. Fails with an ``SqlError`` when no connection can be
        acquired."""
        return self._reserve

    @property
    def safe(self) -> SqlClientService:
        """The client itself (Effect's copy for SafeQL)."""
        return self

    def fields(self) -> ClientFields:
        """What the client was built from, to build a driver's own client
        class on it: ``Driver(extra=..., **client.fields())``."""
        return {
            "acquirer": self.acquirer,
            "compiler": self.compiler,
            "span_attributes": self.span_attributes,
            "transform_rows": self.transform_rows,
            "borrower": self.borrower,
            "driver": self.driver,
            "reserve": self._reserve,
            "transaction_service": self.transaction_service,
            "with_transaction": self._with_transaction,
            "after_commit": self._after_commit,
            "reactivity": self._reactivity,
            "reactive_queue": self._reactive_queue,
        }

    def without_transforms(self) -> Self:
        """A copy of this client that renames neither identifiers nor result
        columns."""
        copy = copy_module.copy(self)
        copy.compiler = self.compiler.without_transform
        copy.transform_rows = None
        return copy

    def with_transaction[A, E, R](self, effect: Effect[A, E, R]) -> Effect[A, E | SqlError, R]:
        """Run ``effect`` in a transaction: it commits if ``effect``
        succeeds and rolls back otherwise (also when interrupted). Nested,
        it is a savepoint.

        Inside, ``Reactivity`` invalidations wait for the outermost commit
        (and are dropped on rollback). ``BeginTransaction`` replaces the
        client's ``BEGIN``. Statements from a fiber that outlives the
        transaction it was forked in fail with an ``SqlError``: use
        ``after_commit`` for work after the commit."""
        require_effect(effect, "effect")
        return self._with_transaction(effect)

    def after_commit[R](self, effect: Effect[None, Never, R]) -> Effect[None, Never, R]:
        """Run ``effect`` once the outermost transaction commits, or now
        outside a transaction.

        Callbacks are dropped if the transaction (or their savepoint) rolls
        back or its ``COMMIT`` fails. They run in registration order, after
        the connection is released and before ``with_transaction`` returns,
        uninterruptibly, with the services in scope when registered minus
        the transaction. A callback that dies is logged at
        ``UnhandledLogLevel``. Registering after the transaction ended is a
        defect."""
        require_effect(effect, "effect")
        return self._after_commit(effect)

    @overload
    def batch(self, statements: tuple[()], /) -> Effect[tuple[()], SqlError]: ...
    @overload
    def batch[A](self, statements: tuple[Statement[A]], /) -> Effect[tuple[list[A]], SqlError]: ...
    @overload
    def batch[A, B](
        self, statements: tuple[Statement[A], Statement[B]], /
    ) -> Effect[tuple[list[A], list[B]], SqlError]: ...
    @overload
    def batch[A, B, C](
        self, statements: tuple[Statement[A], Statement[B], Statement[C]], /
    ) -> Effect[tuple[list[A], list[B], list[C]], SqlError]: ...
    @overload
    def batch[A, B, C, D](
        self, statements: tuple[Statement[A], Statement[B], Statement[C], Statement[D]], /
    ) -> Effect[tuple[list[A], list[B], list[C], list[D]], SqlError]: ...
    @overload
    def batch[A](
        self, statements: Sequence[Statement[A]], /
    ) -> Effect[tuple[list[A], ...], SqlError]: ...
    def batch(self, statements: Sequence[Statement[Any]], /) -> Effect[tuple[Any, ...], SqlError]:
        """Run ``statements`` in order on one connection: each one's rows,
        compiled and renamed by the client that built it, after
        ``CurrentTransformer``. One span covers the batch; it runs on the
        open transaction's connection if there is one. No statements give
        ``()`` without taking a connection.

        PostgreSQL and libSQL send the batch in one round trip and, outside
        ``with_transaction``, run it as one transaction, so a failing
        statement keeps nothing. Other drivers run the statements one at a
        time: wrap the batch in ``with_transaction`` when it must be
        atomic::

            _, rows = yield sql.batch((
                sql("SELECT set_config('app.org', {}, true)", org),
                sql("SELECT * FROM item"),
            ))
        """
        return execute_batch(statements, self.acquirer, self.borrower, self.span_attributes)

    def reactive[A, E, R](self, keys: Keys, effect: Effect[A, E, R]) -> Stream[A, E, R]:
        """``effect``'s results, again each time ``keys`` are
        invalidated."""
        from pyfect import stream

        require_effect(effect, "effect")
        if self._reactive_queue is None:
            return self._reactivity.stream(keys, effect)
        queues = self._reactive_queue(keys, effect).map(stream.from_queue)
        return stream.unwrap(cast("Effect[Stream[A, E, R], E, Scope | R]", queues))

    def reactive_mailbox[A, E, R](
        self, keys: Keys, effect: Effect[A, E, R]
    ) -> Effect[Dequeue[A, E | Done], Never, R | Scope]:
        """A queue of ``effect``'s results, refreshed when ``keys`` are
        invalidated."""
        require_effect(effect, "effect")
        if self._reactive_queue is None:
            return self._reactivity.query(keys, effect)
        return self._reactive_queue(keys, effect)


class SqlClient(Tag[SqlClientService], key="effect/sql/SqlClient"):
    """The SQL client service."""


def make(
    *,
    acquirer: Acquirer,
    compiler: Compiler,
    driver: str,
    span_attributes: SpanAttributes = (),
    borrower: Borrower | None = None,
    transaction_acquirer: Acquirer | None = None,
    transaction_service: type[TransactionConnection] | None = None,
    prepare_transaction_controls: bool = False,
    begin_transaction: str = "BEGIN",
    begin: Callable[[Connection, str | None, Restore], Effect[None, SqlError]] | None = None,
    rollback: str | Callable[[Connection], Effect[None, SqlError]] = "ROLLBACK",
    commit: str | Callable[[Connection], Effect[None, SqlError]] = "COMMIT",
    on_commit_failure: Callable[[Connection], Effect[None, SqlError]] | None = None,
    is_transaction: Callable[[Connection], bool | SqlError] | None = None,
    savepoint: Callable[[str], str] = lambda name: f"SAVEPOINT {name}",
    release_savepoint: Callable[[str], str] | None = None,
    rollback_savepoint: Callable[[str], str] = lambda name: f"ROLLBACK TO SAVEPOINT {name}",
    transform_rows: TransformRows | None = None,
    reactive_queue: ReactiveQueue | None = None,
) -> Effect[SqlClientService, Never, Reactivity]:
    """A client on a driver's connections (Effect's ``SqlClient.make``).

    - ``acquirer`` leases connections; ``borrower`` lends one for a single
      statement outside transactions; ``transaction_acquirer`` (default:
      ``acquirer``) leases those of transactions and ``reserve``
    - ``prepare_transaction_controls``: run ``BEGIN``, ``COMMIT`` and
      ``SAVEPOINT`` prepared (off by default: several databases refuse);
      rollbacks and savepoint releases always run unprepared
    - ``begin(conn, statement, restore)``: starts an outermost transaction,
      given the ``BeginTransaction`` provided, if any, in place of
      ``begin_transaction``, for databases that need more than one
      statement to start one. It runs masked: wrap it in ``restore`` to let
      an interrupt (a timeout, say) end a begin the server has not answered,
      after which ``rollback`` runs. Only do so when an interrupted statement
      returns once the connection can run another one or is closed, which
      ``is_transaction`` then reports
    - ``rollback``: its SQL, or an effect rolling back on the connection
    - ``commit``: its SQL, or an effect committing on the connection;
      ``on_commit_failure`` cleans up when it fails
    - ``is_transaction``: ``True`` while a transaction is open, else
      ``False`` or the error that ended it, such as a lost connection.
      Rollbacks and savepoint releases are then skipped, and the
      transaction's statements and savepoints fail with that error, or a
      generic one, instead of running outside it
    - ``savepoint`` / ``release_savepoint`` / ``rollback_savepoint``: SQL
      for a savepoint name (``effect_sql_<depth>``)
    """
    service = transaction_service or transaction_connection()

    def unprepared(conn: Connection, sql: str) -> Effect[None, SqlError]:
        return conn.execute_unprepared(sql, (), None).as_void()

    def control(conn: Connection, sql: str) -> Effect[None, SqlError]:
        if prepare_transaction_controls:
            return conn.execute(sql, (), None).as_void()
        return unprepared(conn, sql)

    def ended_by_database(conn: Connection) -> Effect[Never, SqlError] | None:
        """The failure of a transaction the database ended itself (SQLite's
        ``INSERT OR ROLLBACK``, a lost connection): a statement would run
        outside it."""
        state = is_transaction is None or is_transaction(conn)
        if isinstance(state, SqlError):
            return fail(state)
        return None if state else _transaction_ended()

    def cleanup(conn: Connection, sql: str) -> Effect[None, SqlError]:
        # Always unprepared, so a prepared statement the backend has dropped
        # cannot stop a rollback or a savepoint release.
        return unprepared(conn, sql) if ended_by_database(conn) is None else _Succeed(None)

    def roll_back(conn: Connection) -> Effect[None, SqlError]:
        if isinstance(rollback, str):
            return cleanup(conn, rollback)
        return rollback(conn) if ended_by_database(conn) is None else _Succeed(None)

    def default_begin(
        conn: Connection, statement: str | None, _restore: Restore
    ) -> Effect[None, SqlError]:
        # Unlike the client's own, a provided statement isn't fixed, so it
        # isn't prepared.
        if statement is None:
            return control(conn, begin_transaction)
        return unprepared(conn, statement)

    def name(depth: int) -> str:
        return f"effect_sql_{depth}"

    def open_connection(conn: Connection) -> Effect[Connection, SqlError]:
        return ended_by_database(conn) or _Succeed(conn)

    def connection_of(level: TransactionLevel) -> Effect[Connection, SqlError]:
        # Effect's transaction lifetime is checked first: once it ended, the
        # connection may be closed, and the driver can't be asked.
        return active_transaction_connection(level).flat_map(open_connection)

    def begin_savepoint(conn: Connection, depth: int) -> Effect[None, SqlError]:
        # In SQLite, SAVEPOINT outside a transaction starts a new one.
        return ended_by_database(conn) or control(conn, savepoint(name(depth)))

    release = release_savepoint
    tx_acquirer = transaction_acquirer or acquirer
    with_transaction = WithTransaction(
        TransactionOptions(
            transaction_service=service,
            span_attributes=tuple(span_attributes),
            acquire_connection=lambda restore: restore(tx_acquirer),
            begin=default_begin if begin is None else begin,
            savepoint=begin_savepoint,
            release_savepoint=None
            if release is None
            else lambda conn, depth: cleanup(conn, release(name(depth))),
            commit=(lambda conn: control(conn, commit)) if isinstance(commit, str) else commit,
            on_commit_failure=on_commit_failure,
            rollback=roll_back,
            rollback_savepoint=lambda conn, depth: cleanup(conn, rollback_savepoint(name(depth))),
        )
    )

    def in_transaction(fiber: Fiber[Any, Any]) -> Effect[Connection, SqlError, Scope]:
        found, level = fiber._context.lookup(service)
        return connection_of(level) if found else acquirer

    get_connection: Acquirer = _WithFiber(in_transaction)

    client_borrower: Borrower | None = None
    if borrower is not None:
        lend = borrower

        # A statement in a transaction runs on its connection, so only
        # statements outside one borrow.
        def borrow[A, E, R](
            f: Callable[[Connection], Effect[A, E, R]],
        ) -> Effect[A, E | SqlError, R]:
            def body(fiber: Fiber[Any, Any]) -> Effect[A, E | SqlError, R]:
                found, level = fiber._context.lookup(service)
                return connection_of(level).flat_map(f) if found else lend(f)

            return _WithFiber(body)

        client_borrower = borrow

    def build(reserve: Acquirer, reactivity: ReactivityService) -> SqlClientService:
        return SqlClientService(
            acquirer=get_connection,
            compiler=compiler,
            span_attributes=span_attributes,
            transform_rows=transform_rows,
            borrower=client_borrower,
            driver=driver,
            reserve=reserve,
            transaction_service=service,
            with_transaction=with_transaction,
            after_commit=make_after_commit(service),
            reactivity=reactivity,
            reactive_queue=reactive_queue,
        )

    def with_scope(fiber: Fiber[Any, Any]) -> Effect[SqlClientService, Never, Reactivity]:
        found, owner = fiber._context.lookup(Scope)
        reserve = _leased(owner, tx_acquirer) if found else tx_acquirer
        return Reactivity().map(lambda reactivity: build(reserve, reactivity))

    return _WithFiber(with_scope)


def _leased(owner: CloseableScope, acquirer: Acquirer) -> Acquirer:
    """``acquirer``, holding its connection in a child of ``owner`` (the
    scope the client was made in) that the caller's scope closes, or
    ``owner`` first if it closes before. A driver's pool waits for the
    connections it lent when it shuts down, so it must never wait for a
    scope closed after it."""
    lease = owner.fork().tap(lambda lease: add_finalizer(lease.close)).uninterruptible()
    return lease.flat_map(lambda lease: acquirer.pipe(provide(lease)))


__all__ = ["ClientFields", "ReactiveQueue", "SqlClient", "SqlClientService", "make"]
