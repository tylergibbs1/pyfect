"""Effect's ``test/persistence/PersistedQueueSqlTest.ts`` (its
``suiteWith(it)``): the delayed-offer and claim-ownership checks each SQL
driver runs, as a class a test module subclasses with ``make_client``.

The store reads only the database's clock for delays, so the delay titles
measure on that clock (``db_now_millis``), where Effect measures with the test
process's clock and so also asserts that the two clocks agree within
``CLOCK_TOLERANCE``. A loaded machine breaks that (three SQL Server titles
once failed together in one loaded run), so each failure message gives both
clocks' elapsed times. The claim titles expire a lock by backdating it, never
by waiting for the database's clock, and renew locks only when they adjust the
TestClock (Effect's ``TestClock.withLive`` around the waits only).
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any, Literal, Never, get_args

import pytest

import pyfect as fx
from pyfect import schedule, testing
from pyfect import schema as S
from pyfect.clock import now_nanos
from pyfect.duration import Input as DurationInput
from pyfect.latch import Latch
from pyfect.persistence import persisted_queue as pq
from pyfect.persistence._columns import column_int
from pyfect.sql import SqlClient

type Body = Any


CLOCK_TOLERANCE = 100
"""Milliseconds a delay check allows (SQL Server's ``SYSDATETIME()`` advances
in coarse ticks), far below the half-second and multi-second errors the delay
checks guard against."""


def now_millis() -> Generator[Any, Any, int]:
    return (yield from now_nanos()) // 1_000_000


def db_now_millis() -> Generator[Any, Any, int]:
    """The database's current time, in milliseconds, read from the clock the
    store's delays use, to the full precision the database keeps (MySQL's
    and SQLite's store statements drop the fraction; this read keeps it)."""
    sql = yield from SqlClient()
    rows = yield from sql.on_dialect_or_else(
        pg=lambda: sql("SELECT FLOOR(EXTRACT(EPOCH FROM clock_timestamp()) * 1000)::BIGINT AS ms"),
        mysql=lambda: sql("SELECT CAST(FLOOR(UNIX_TIMESTAMP(NOW(6)) * 1000) AS SIGNED) AS ms"),
        mssql=lambda: sql("SELECT DATEDIFF_BIG(MILLISECOND, '1970-01-01', SYSDATETIME()) AS ms"),
        or_else=lambda: sql(
            "SELECT CAST(FLOOR((julianday('now') - 2440587.5) * 86400000) AS INTEGER) AS ms"
        ),
    )
    return column_int(rows[0]["ms"])


def at_least(delay_millis: int, db_elapsed: int, host_elapsed: int) -> tuple[bool, str]:
    """Whether ``db_elapsed`` covers ``delay_millis`` within ``CLOCK_TOLERANCE``,
    and a message naming both clocks' elapsed times for a failure."""
    message = (
        f"delivered after {db_elapsed} ms on the database's clock "
        f"({host_elapsed} ms on the test process's), before the {delay_millis} ms delay"
    )
    return db_elapsed >= delay_millis - CLOCK_TOLERANCE, message


type SuiteTable = Literal[
    "effect_queue_delay_boundary",
    "effect_queue_retry_boundary",
    "effect_queue_delay_transaction",
    "effect_queue_commit_wake",
    "effect_queue_until_executed_transactions",
    "effect_queue_until_executed_mixed",
    "effect_queue_stale_failure_same",
    "effect_queue_stale_failure_other",
    "effect_queue_stale_success_same",
]
"""A table of the suite's own titles: each takes its queue through
``suite_queue`` or ``make_ownership_queue``, which accept only these, so
pyright rejects a title whose table no test module drops."""

TABLES: tuple[SuiteTable, ...] = get_args(SuiteTable.__value__)
"""Every ``SuiteTable``: a server database's test module drops these (and
their migration tables) before each test of the suite."""


def make_queue(
    table_name: str,
    poll_interval: DurationInput = "10 millis",
    retry_schedule: schedule.Schedule[Any, Any, Any, Any] | None = None,
) -> Generator[Any, Any, pq.PersistedQueue[str]]:
    store = yield from pq.make_store_sql(table_name=table_name, poll_interval=poll_interval)
    factory = yield from pq.make_factory.pipe(fx.provide_service(pq.PersistedQueueStore, store))
    if retry_schedule is None:
        return (yield from factory.make(name=table_name, schema=S.String))
    return (
        yield from factory.make(name=table_name, schema=S.String, retry_schedule=retry_schedule)
    )


def await_mid_second() -> Generator[Any, Any]:
    """Wait until mid-way through a second of the database's clock, so a
    whole-second database clock drops about half a second while a slow write
    still lands in the same second."""
    while True:
        millis = (yield from db_now_millis()) % 1000
        if 500 <= millis < 600:
            return
        yield from fx.sleep("10 millis")


def suite_queue(
    table_name: SuiteTable,
    poll_interval: DurationInput = "10 millis",
    retry_schedule: schedule.Schedule[Any, Any, Any, Any] | None = None,
) -> Generator[Any, Any, pq.PersistedQueue[str]]:
    return (yield from make_queue(table_name, poll_interval, retry_schedule))


def make_ownership_queue(
    table_name: SuiteTable,
) -> Generator[Any, Any, pq.PersistedQueue[str]]:
    store = yield from pq.make_store_sql(
        table_name=table_name,
        poll_interval="100 millis",
        lock_refresh_interval="100 millis",
        lock_expiration="1 second",
    )
    factory = yield from pq.make_factory.pipe(fx.provide_service(pq.PersistedQueueStore, store))
    return (
        yield from factory.make(name=table_name, schema=S.String, retry_schedule=schedule.spaced(0))
    )


def _succeed[A](value: A, _meta: pq.Metadata) -> fx.Effect[A]:
    return fx.succeed(value)


_STALE_TABLES: dict[tuple[str, bool], SuiteTable] = {
    ("failure", True): "effect_queue_stale_failure_same",
    ("failure", False): "effect_queue_stale_failure_other",
    ("success", True): "effect_queue_stale_success_same",
}


class PersistedQueueSqlSuite:
    """``PersistedQueue SQL delays`` and ``PersistedQueue SQL claims``: a
    test module subclasses it as ``Test...`` with ``client``, the
    ``SqlClient`` layer for one test."""

    def client(self) -> fx.Layer[SqlClient, Any]:
        raise NotImplementedError

    def run(self, body: Body, *, live: bool = True) -> None:
        program = fx.scoped(fx.gen(body))
        if live:
            program = testing.with_live(program)
        testing.run_test(program.pipe(fx.provide(self.client())))

    # --- PersistedQueue SQL delays ------------------------------------------------------

    def test_never_delivers_a_delayed_offer_early_at_a_second_boundary(self) -> None:
        """PersistedQueue SQL delays / never delivers a delayed offer early at a second
        boundary"""

        def body():
            queue = yield from suite_queue("effect_queue_delay_boundary")
            yield from await_mid_second()

            offered_at = yield from db_now_millis()
            host_offered_at = yield from now_millis()
            yield from queue.offer("delayed", delay="1 second")
            yield from queue.take(_succeed)
            ok, message = at_least(
                1000,
                (yield from db_now_millis()) - offered_at,
                (yield from now_millis()) - host_offered_at,
            )
            assert ok, message

        self.run(body)

    def test_never_retries_a_failed_job_early_at_a_second_boundary(self) -> None:
        """PersistedQueue SQL delays / never retries a failed job early at a second boundary"""

        def body():
            queue = yield from suite_queue(
                "effect_queue_retry_boundary", "10 millis", schedule.spaced("1 second")
            )
            yield from queue.offer("job")

            def times() -> Generator[Any, Any, tuple[int, int]]:
                return ((yield from db_now_millis()), (yield from now_millis()))

            # time both handlers, leaving out the acknowledgement writes
            def fail_mid_second(_: str, __: pq.Metadata) -> fx.Effect[Never, tuple[int, int]]:
                return fx.gen(await_mid_second).and_then(fx.gen(times).flat_map(fx.fail))

            failed_at = yield from queue.take(fail_mid_second).catch_if(
                lambda e: isinstance(e, tuple), fx.succeed
            )
            assert isinstance(failed_at, tuple)
            retried_at = yield from queue.take(lambda _, __: fx.gen(times))
            ok, message = at_least(1000, retried_at[0] - failed_at[0], retried_at[1] - failed_at[1])
            assert ok, message

        self.run(body)

    def test_measures_the_delay_from_an_offer_made_inside_a_transaction(self) -> None:
        """PersistedQueue SQL delays / measures the delay from an offer made inside a
        transaction"""

        def body():
            sql = yield from SqlClient()
            queue = yield from suite_queue("effect_queue_delay_transaction")

            # the transaction starts well before the offer
            def offer() -> Generator[Any, Any, tuple[int, int]]:
                yield from fx.sleep("2 seconds")
                offered_at = ((yield from db_now_millis()), (yield from now_millis()))
                yield from queue.offer("delayed", delay="3 seconds")
                return offered_at

            offered_at, host_offered_at = yield from sql.with_transaction(fx.gen(offer))
            yield from queue.take(_succeed)
            ok, message = at_least(
                3000,
                (yield from db_now_millis()) - offered_at,
                (yield from now_millis()) - host_offered_at,
            )
            assert ok, message

        self.run(body)

    def test_wakes_a_waiting_taker_once_an_offer_made_inside_a_transaction_commits(
        self,
    ) -> None:
        """PersistedQueue SQL delays / wakes a waiting taker once an offer made inside a
        transaction commits"""

        def body():
            sql = yield from SqlClient()
            # no test waits out this poll interval: only the offer's wake-up
            # can deliver the element
            queue = yield from suite_queue("effect_queue_commit_wake", "1 hour")
            taken = yield from queue.take(_succeed).fork_scoped()

            # the transaction stays open after the offer, long enough for a
            # wake-up sent before the commit to find nothing
            yield from sql.with_transaction(
                queue.offer("committed").and_then(fx.sleep("500 millis"))
            )

            value = yield from taken.join().timeout_option("5 seconds")
            assert value == fx.Some("committed")

        self.run(body)

    # --- PersistedQueue SQL offers ------------------------------------------------------

    def test_until_executed_offers_of_the_same_new_id_from_concurrent_transactions_succeed(
        self,
    ) -> None:
        """PersistedQueue SQL offers / untilExecuted offers of the same new id from concurrent
        transactions succeed"""

        def body():
            sql = yield from SqlClient()
            queue = yield from suite_queue("effect_queue_until_executed_transactions")

            # each round's id is new, so both transactions find no row for it
            for round_ in range(10):
                yield from fx.for_each(
                    [1, 2],
                    lambda n, round_=round_: sql.with_transaction(
                        queue.offer(f"offer-{n}", id=f"job-{round_}", deduplicate="untilExecuted")
                    ),
                    concurrency="unbounded",
                    discard=True,
                )

        self.run(body)

    def test_an_until_executed_re_offer_is_atomic_with_concurrent_default_offers(self) -> None:
        """PersistedQueue SQL offers / an untilExecuted re-offer is atomic with concurrent
        default offers"""

        def body():
            queue = yield from suite_queue("effect_queue_until_executed_mixed")
            id = "mixed-id"
            yield from queue.offer("first", id=id)
            yield from queue.take(_succeed)

            # default offers either see the completed element or the re-offer,
            # so none of them is stored
            reoffer = yield from queue.offer("reoffer", id=id, deduplicate="untilExecuted").fork()
            while reoffer.poll_unsafe() is None:
                yield from queue.offer("retry", id=id)
            yield from reoffer.join()

            assert (yield from queue.take(_succeed)) == "reoffer"

        self.run(body)

    # --- PersistedQueue SQL claims ------------------------------------------------------

    @pytest.mark.parametrize(
        ("settlement", "same_store"),
        [("failure", True), ("failure", False), ("success", True)],
        ids=["failure-same", "failure-other", "success-same"],
    )
    def test_a_stale_settlement_preserves_a_newer_claim(
        self, settlement: Literal["failure", "success"], same_store: bool
    ) -> None:
        """PersistedQueue SQL claims / a stale ${settlement} preserves a newer claim from
        ${sameStore ? "the same" : "another"} store"""

        def body():
            sql = (yield from SqlClient()).without_transforms()
            table_name = _STALE_TABLES[settlement, same_store]
            table = sql.identifier(table_name)
            stale = yield from make_ownership_queue(table_name)
            queue = stale if same_store else (yield from make_ownership_queue(table_name))
            expire_lock = sql("UPDATE {} SET acquired_at = '2000-01-01 00:00:00'", table)
            live_locks = sql("SELECT id FROM {} WHERE acquired_at > '2000-01-01 00:00:00'", table)
            yield from stale.offer("job", id="job-1")

            a_taken = Latch()
            a_release = Latch()

            def a(_value: str, _meta: pq.Metadata) -> fx.Effect[None, str]:
                end: fx.Effect[None, str] = fx.fail("boom") if settlement == "failure" else fx.void
                return a_taken.open().and_then(a_release.wait()).and_then(end)

            a_fiber = yield from stale.take(a).fork_scoped()
            yield from testing.with_live(a_taken.wait().timeout("5 seconds"))
            yield from expire_lock

            b_taken = Latch()

            def b(value: str, meta: pq.Metadata) -> fx.Effect[None]:
                assert value == "job"
                assert meta.attempts == 2
                return b_taken.open().and_then(fx.never)

            replacement = yield from queue.take(b).fork_scoped()
            yield from testing.with_live(b_taken.wait().timeout("5 seconds"))

            yield from a_release.open()
            yield from a_fiber.await_exit()

            # A cleared acquired_at would allow another take despite acquired_by.
            assert len((yield from live_locks)) == 1

            # Refreshing the backdated lock proves the replacement is still registered.
            yield from expire_lock
            rounds = 0
            while not (yield from live_locks):
                assert rounds < 100, "the replacement's lock was not refreshed"
                rounds += 1
                yield from testing.adjust("100 millis")
                yield from testing.with_live(fx.sleep("50 millis"))

            # Interrupting the replacement must return the job without consuming an attempt.
            yield from replacement.interrupt()
            redelivered = yield from testing.with_live(
                queue.take(lambda value, meta: fx.succeed((value, meta.id, meta.attempts))).timeout(
                    "5 seconds"
                )
            )
            assert redelivered == ("job", "job-1", 2)

        self.run(body, live=False)
