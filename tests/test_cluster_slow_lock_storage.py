"""Runners whose lock storage is slow or fails for a while (Effect-TS/effect#11756).

Ports of Effect's new tests in ``Sharding.test.ts`` and platform-node's
``SqlRunnerStorage.integration.test.ts``; their docstrings are the Effect test titles. The SQL
storage runs on a PostgreSQL client whose lock table is in memory, so the TestClock drives its
deadlines. ``tests/oracle/test_sql_runner_storage_slow.py`` has those that need a server.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import pytest
from oracle._failover_storage import FailoverState, failover_storage_layer

import pyfect as fx
from pyfect import reactivity, testing
from pyfect.cluster import (
    message_storage,
    runner_health,
    runners,
    sharding,
    sharding_config,
    snowflake,
    sql_runner_storage,
)
from pyfect.cluster._shard_lock import LockCheck
from pyfect.cluster.machine_id import MachineId
from pyfect.cluster.runner import Runner
from pyfect.cluster.runner_address import RunnerAddress
from pyfect.cluster.runner_storage import RunnerStorage, RunnerStorageService
from pyfect.cluster.shard_id import ShardId
from pyfect.cluster.shard_id import make as shard
from pyfect.cluster.sharding_config import ShardingConfigService
from pyfect.exit import Failure, Success
from pyfect.latch import Latch
from pyfect.sql import client as sql_client
from pyfect.sql.client import SqlClient
from pyfect.sql.pg.client import make_compiler

ADDRESS = RunnerAddress(host="localhost", port=1234)
DEADLINE = fx.duration.seconds(1)


def _sharding(
    storage: fx.Layer[RunnerStorage], config: ShardingConfigService
) -> fx.Layer[sharding.Sharding]:
    return (
        sharding.layer.pipe(fx.layer.provide(storage))
        .pipe(fx.layer.provide(runner_health.layer_noop))
        .pipe(fx.layer.provide(runners.layer_noop))
        .pipe(fx.layer.provide(message_storage.layer_memory))
        .pipe(fx.layer.provide(snowflake.layer_generator))
        .pipe(fx.layer.provide(sharding_config.layer(config)))
    )


@testing.effect
def test_releases_shards_acquired_as_lock_storage_becomes_unhealthy_in_one_bulk_release():
    """releases shards acquired as lock storage becomes unhealthy in one bulk release"""
    state = FailoverState(other_runner_healthy=True)
    acquiring = Latch(True)
    all_shards = [shard("default", n) for n in range(1, 5)]

    def gated(storage: RunnerStorageService) -> RunnerStorageService:
        def acquire(address: RunnerAddress, shards: Iterable[ShardId]) -> fx.Effect[Any, Any]:
            return acquiring.wait().and_then(storage.acquire(address, shards))

        return copy.replace(storage, acquire=acquire)

    config = replace(
        sharding_config.DEFAULTS,
        runner_address=ADDRESS,
        shards_per_group=len(all_shards),
        shard_lock_expiration=fx.duration.millis(300),
        shard_lock_refresh_interval=fx.duration.seconds(1),
        entity_termination_timeout=fx.duration.zero,
        entity_message_poll_interval=fx.duration.millis(10),
        refresh_assignments_interval=fx.duration.millis(10),
    )
    layer = _sharding(failover_storage_layer(state, gated), config)

    @fx.gen
    def body():
        service = yield from sharding.Sharding()

        def owned() -> int:
            return sum(service.has_shard_id(s) for s in all_shards)

        while owned() == 0:
            yield from testing.adjust("10 millis")
        assert owned() < len(all_shards)
        yield from testing.adjust("1 second")

        # Hang the refresh, and let acquire complete after lock storage turns unhealthy.
        state.blackholed = True
        acquiring.close_unsafe()
        refreshes = len(state.refresh_calls)
        while len(state.refresh_calls) == refreshes:
            yield from testing.adjust("1 millis")
        state.other_runner_healthy = False
        while owned() > 0:
            yield from testing.adjust("1 millis")
        acquires = len(state.acquire_calls)
        yield from acquiring.open()
        while len(state.acquire_calls) == acquires:
            yield from testing.adjust("1 millis")
        assert state.acquire_calls[-1].shards

        state.blackholed = False
        while owned() < len(all_shards):
            yield from testing.adjust("10 millis")
        assert state.release_calls == []
        assert len(state.release_all_calls) == 1

    yield from body.pipe(fx.provide(layer))


@dataclass(eq=False)
class LockServer:
    """The advisory locks of a PostgreSQL server, and the connections made to it."""

    locks: dict[int, int] = field(default_factory=dict[int, int])
    """The connection that holds each lock."""
    statements: list[str] = field(default_factory=list[str])
    connections: int = 0
    delay: fx.Duration = fx.duration.zero
    """How long each statement takes."""
    close_delay: fx.Duration = fx.duration.zero
    """How long closing a connection takes."""
    reachable: bool = True
    """While false, connections are lost: their statements never answer, also later on."""

    def reserve(self) -> fx.Effect[LockConnection, Any, fx.Scope]:
        def open_connection() -> LockConnection:
            self.connections += 1
            return LockConnection(self, self.connections)

        def close(connection: LockConnection, _: object) -> fx.Effect[None]:
            def closed() -> None:
                for number, holder in list(self.locks.items()):
                    if holder == connection.session:
                        del self.locks[number]

            return fx.sleep(self.close_delay).and_then(fx.sync(closed))

        return fx.acquire_release(fx.sync(open_connection), close)


@dataclass(eq=False)
class LockConnection:
    server: LockServer
    session: int
    lost: bool = False

    def _answer(self, sql: str) -> Sequence[Any]:
        locks = self.server.locks
        if "pg_try_advisory_lock" in sql:
            wanted = re.findall(r'pg_try_advisory_lock\(-?\d+, (\d+)\) AS "([^"]+)"', sql)
            return [
                {
                    name: locks.setdefault(int(number), self.session) == self.session
                    for number, name in wanted
                }
            ]
        if "pg_backend_pid(), " in sql:
            return [(self.session, None)]
        if "FROM pg_locks" in sql:
            return [(number,) for number, holder in locks.items() if holder == self.session]
        return []

    def _run(self, sql: str) -> fx.Effect[Any]:
        def run() -> fx.Effect[Any]:
            self.server.statements.append(sql)
            self.lost = self.lost or not self.server.reachable
            if self.lost:
                return fx.never
            return fx.sleep(self.server.delay).map(lambda _: self._answer(sql))

        return fx.suspend(run)

    def execute(self, sql: str, _params: Any, _transform: Any, /) -> fx.Effect[Any]:
        return self._run(sql)

    def execute_raw(self, sql: str, _params: Any, /) -> fx.Effect[Any]:
        return self._run(sql)

    def execute_values(self, sql: str, _params: Any, /) -> fx.Effect[Any]:
        return self._run(sql)

    def execute_values_unprepared(self, sql: str, _params: Any, /) -> fx.Effect[Any]:
        return self._run(sql)

    def execute_unprepared(self, sql: str, _params: Any, _transform: Any, /) -> fx.Effect[Any]:
        return self._run(sql)

    def execute_stream(self, _sql: str, _params: Any, _transform: Any, /) -> Any:
        raise AssertionError("the lock connection streams nothing")


@fx.fn
def make_storage(server: LockServer):
    """The SQL runner storage with its lock connection on ``server``, and ``DEADLINE`` for each
    lock operation. The shared pool is another server's, which always answers."""
    client = yield from sql_client.make(
        acquirer=LockServer().reserve(),
        transaction_acquirer=server.reserve(),
        compiler=make_compiler(None, True),
        driver="pg",
    ).pipe(fx.provide(reactivity.layer))
    config = replace(sharding_config.DEFAULTS, shard_lock_refresh_interval=DEADLINE)
    return (
        yield from sql_runner_storage.make_storage()
        .pipe(fx.provide_service(SqlClient, client))
        .pipe(fx.provide(sharding_config.layer(config)))
    )


@testing.effect
def test_checks_the_locks_of_shards_that_reply_together_with_one_query():
    """checks the locks of shards that reply together with one query"""
    server = LockServer()
    storage = yield from make_storage(server)
    held = [shard("default", n) for n in range(1, 9)]
    not_held = shard("default", 9)
    assert (yield from storage.acquire(ADDRESS, held)) == held

    # One at a time, these would take 9 queries: the first runs alone, and the rest share the
    # one queued behind it.
    server.delay = fx.duration.millis(200)
    server.statements.clear()

    def confirm(checked: ShardId) -> fx.Effect[bool, Any]:
        refreshed = storage.refresh(ADDRESS, [checked]).pipe(fx.provide_service(LockCheck, True))
        return refreshed.map(lambda shards: checked in shards)

    checks = yield from fx.for_each([*held, not_held], confirm, concurrency="unbounded").fork()
    yield from testing.adjust("400 millis")
    server.delay = fx.duration.zero
    assert (yield from checks.join()) == [*(True for _ in held), False]
    assert len(server.statements) == 2
    assert all("FROM pg_locks" in statement for statement in server.statements)


@testing.effect
def test_after_a_lock_operation_fails_an_empty_refresh_waits_for_the_lock_connection():
    """after a lock operation fails, an empty refresh waits for the reserved connection's
    replacement"""
    server = LockServer()
    storage = yield from make_storage(server)
    shards = [shard("default", 1)]
    yield from storage.acquire(ADDRESS, shards)
    server.reachable = False

    # Lock operations are stuck behind the lost connection, and so is the liveness probe that
    # follows a failed one.
    for refreshed in (shards, []):
        refresh = yield from storage.refresh(ADDRESS, refreshed).fork()
        yield from testing.adjust(DEADLINE)
        assert isinstance((yield from refresh.await_exit()), Failure)

    connections = server.connections
    server.reachable = True
    probe = yield from storage.refresh(ADDRESS, []).retry(times=5).fork()
    yield from testing.adjust(DEADLINE.times(5))
    assert (yield from probe.join()) == []
    assert server.connections > connections
    # The replaced session lost its lock, so the runner takes it again.
    assert (yield from storage.acquire(ADDRESS, shards)) == shards


@testing.effect
def test_starts_an_operations_deadline_once_the_operations_queued_before_it_finish():
    """starts an operation's deadline once the operations queued before it finish"""
    server = LockServer()
    storage = yield from make_storage(server)
    shards = [shard("default", 1)]
    yield from storage.acquire(ADDRESS, shards)
    # The lost connection also takes its time to close.
    server.reachable = False
    server.close_delay = DEADLINE.times(3)
    lost = yield from storage.refresh(ADDRESS, shards).fork()
    yield from testing.adjust(DEADLINE)
    assert isinstance((yield from lost.await_exit()), Failure)
    server.reachable = True
    server.delay = fx.duration.millis(200)
    connections = server.connections

    # The first times out on the pending connection, and the one behind it runs on the
    # replacement, whose session holds no lock.
    first = yield from storage.refresh(ADDRESS, shards).fork()
    second = yield from storage.refresh(ADDRESS, shards).fork()
    yield from testing.adjust(DEADLINE.times(2))
    assert isinstance((yield from first.await_exit()), Failure)
    assert (yield from second.await_exit()) == Success([])
    assert server.connections == connections + 1
    server.delay = server.close_delay = fx.duration.zero
    yield from testing.adjust(DEADLINE.times(3))


@pytest.mark.parametrize("holds_shards", [True, False], ids=["with shards", "without shards"])
@testing.effect
def test_a_runner_recovers_from_a_lost_lock_connection(holds_shards: bool):
    """pyfect: the runner gives up on a lock operation when the storage does, so a connection
    that never answers is still replaced, also by a runner with no shard to release."""
    server = LockServer()
    all_shards = [shard("default", n) for n in range(1, 4)]
    if not holds_shards:
        server.locks = {1_000_000 + s.id: 0 for s in all_shards}
    storage = yield from make_storage(server)
    config = replace(
        sharding_config.DEFAULTS,
        runner_address=ADDRESS,
        shards_per_group=len(all_shards),
        shard_lock_refresh_interval=DEADLINE,
        entity_termination_timeout=fx.duration.zero,
        refresh_assignments_interval=fx.duration.millis(100),
    )
    registered = Runner(address=ADDRESS, groups=("default",), weight=1)

    def register(_runner: Runner, _healthy: bool) -> fx.Effect[MachineId]:
        return fx.succeed(MachineId(1))

    listed = copy.replace(
        storage,
        register=register,
        get_runners=fx.succeed([(registered, True)]),
    )
    layer = _sharding(fx.layer.succeed(RunnerStorage, listed), config)

    @fx.gen
    def body():
        service = yield from sharding.Sharding()

        def owned() -> int:
            return sum(service.has_shard_id(s) for s in all_shards)

        yield from testing.adjust("5 seconds")
        assert owned() == (len(all_shards) if holds_shards else 0)
        server.reachable = False
        yield from testing.adjust("10 seconds")
        assert owned() == 0
        server.reachable = True
        server.locks = {number: holder for number, holder in server.locks.items() if holder}
        yield from testing.adjust("10 seconds")
        assert owned() == len(all_shards)

    yield from body.pipe(fx.provide(layer))
