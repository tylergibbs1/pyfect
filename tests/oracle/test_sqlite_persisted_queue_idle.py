"""Ports of Effect's ``sql-sqlite-node/test/PersistedQueue.test.ts``: the
SQL store's lock refreshes, over a SQLite database in a temporary
directory. Its ``PersistedQueueTest`` suite runs in
``test_sqlite_persisted_queue.py``.

Adapted: Effect's ``Proxy`` around the client is ``_DelayedRefresh``, a
client that delegates everything and delays the next lock refresh after
it runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, LiteralString, cast

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.clock import Clock, ClockService
from pyfect.duration import Duration
from pyfect.latch import Latch
from pyfect.persistence import persisted_queue as pq
from pyfect.sql import sqlite
from pyfect.sql.client import SqlClient, SqlClientService


@dataclass
class _CountingClock:
    """The test clock, counting the sleeps started."""

    inner: ClockService
    sleeps: int = 0

    def current_time_millis_unsafe(self) -> float:
        return self.inner.current_time_millis_unsafe()

    def monotonic_unsafe(self) -> float:
        return self.inner.monotonic_unsafe()

    def now_nanos_unsafe(self) -> int:
        return self.inner.now_nanos_unsafe()

    def monotonic_nanos_unsafe(self) -> int:
        return self.inner.monotonic_nanos_unsafe()

    def sleep(self, duration: Duration) -> fx.Effect[None]:
        def start() -> fx.Effect[None]:
            self.sleeps += 1
            return self.inner.sleep(duration)

        return fx.suspend(start)


@dataclass
class _DelayedRefresh:
    """``sql``, with the next lock refresh held for 8 seconds after it ran."""

    sql: SqlClientService
    slow_next_refresh: bool = field(default=False)

    def __call__(self, template: LiteralString, *args: Any, **kwargs: Any) -> Any:
        statement = self.sql(template, *args, **kwargs)
        if self.slow_next_refresh and "SET acquired_at = {} WHERE" in template:
            self.slow_next_refresh = False
            return statement.tap(lambda _: fx.sleep("8 seconds"))
        return statement

    def without_transforms(self) -> SqlClientService:
        return cast("SqlClientService", self)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.sql, name)


@testing.effect
def test_does_not_schedule_periodic_sleeps_while_idle_and_resumes_lease_refreshes(
    tmp_path: Path,
):
    """does not schedule periodic sleeps while idle and resumes lease refreshes when work arrives"""
    clock = _CountingClock((yield from Clock()))

    def body():
        sql = (yield from SqlClient()).without_transforms()
        delayed = _DelayedRefresh(sql)
        store = yield from (
            pq.make_store_sql(lock_refresh_interval="30 seconds")
            .pipe(fx.provide_service(SqlClient, cast("SqlClientService", delayed)))
            .pipe(fx.provide_service(Clock, clock))
        )
        factory = yield from pq.make_factory.pipe(fx.provide_service(pq.PersistedQueueStore, store))
        queue = yield from factory.make(name="idle-wakeup-test", schema=S.String)

        expire_lock = sql("UPDATE effect_queue SET acquired_at = '2000-01-01 00:00:00'")
        live_locks = sql("SELECT id FROM effect_queue WHERE acquired_at > '2000-01-01 00:00:00'")

        yield from testing.adjust("1 day")
        assert clock.sleeps == 0

        yield from queue.offer("job")
        taken = Latch()
        release = Latch()
        worker = yield from fx.scope.fork_scoped(
            queue.take(lambda _, __: taken.open().and_then(release.wait()))
        )
        yield from testing.with_live(taken.wait().timeout("5 seconds"))

        yield from expire_lock
        delayed.slow_next_refresh = True
        yield from testing.adjust("30 seconds")
        assert len((yield from live_locks)) == 1

        # The 8-second delay must not shift the next refresh past 60 seconds.
        yield from expire_lock
        yield from testing.adjust("30 seconds")
        assert len((yield from live_locks)) == 1

        yield from release.open()
        yield from worker.join()
        yield from testing.adjust("1 minute")
        clock.sleeps = 0
        yield from testing.adjust("1 day")
        assert clock.sleeps == 0

    client = sqlite.layer(sqlite.SqliteClientConfig(filename=str(tmp_path / "test.db")))
    yield from fx.scoped(fx.gen(body)).pipe(fx.provide(client))
