"""Ports of the ``requestsForAddress`` cases (Effect #10885) of Effect's
``test/cluster/MessageStorage.test.ts`` and platform-node's
``SqlMessageStorage.integration.test.ts``."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any, TypedDict

import pytest

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import message_storage, shard_id, sharding_config, snowflake
from pyfect.cluster.message_storage import (
    NOOP,
    MessageStorage,
    SaveDuplicate,
    SaveSuccess,
)
from pyfect.rpc import make as make_rpc

from ._cluster_messages import (
    GetUserRpc,
    LongKeyPayload,
    LongKeyRpc,
    PrimaryKeyPayload,
    PrimaryKeyTest,
    StreamRpc,
    make_chunk_reply,
    make_reply,
    make_request,
)
from ._sql_storage_backends import (
    BACKENDS,
    Backend,
    Env,
    fresh_prefix,
    make_backend,
    mysql,
    run,
)

type Body = Generator[fx.Effect[Any, Any, Any], Any]


class _Id(TypedDict):
    id: int


class _TextId(TypedDict):
    id: str


def _ids(found: list[Any]) -> list[Any]:
    return sorted(request["payload"]["id"] for request in found)


@testing.effect
def test_requests_for_address_matches_exactly_across_shards():
    """requestsForAddress returns requests matching type, id and tag exactly across shards"""
    layer = message_storage.layer_memory.pipe(
        fx.layer.provide_merge(snowflake.layer_generator)
    ).pipe(fx.layer.provide(sharding_config.layer_defaults))

    def body() -> Body:
        storage = yield from MessageStorage()

        def save(id: int, **options: Any) -> fx.Effect[Any, Any, Any]:
            payload: Any = {"id": id} if "rpc" in options else PrimaryKeyPayload(id=id)
            chosen: dict[str, Any] = {"rpc": PrimaryKeyTest, "payload": payload, **options}
            return make_request(**chosen).tap(storage.save_request)

        unprocessed = yield from save(1)
        processed = yield from save(2)
        yield from storage.save_reply((yield from make_reply(processed)))
        yield from save(3, rpc=GetUserRpc)
        yield from save(4, shard=shard_id.make("default", 2))
        yield from save(5, rpc=make_rpc("primarykeytest", payload=S.Struct(_Id)))
        yield from save(6, entity_id="2")
        yield from save(7, entity_type="Test")

        address = unprocessed.envelope.address
        found = yield from storage.requests_for_address(address=address, tag=PrimaryKeyTest.tag)
        assert _ids(found) == [1, 2, 4]
        assert (yield from NOOP.requests_for_address(address=address, tag="run")) == []

    yield from fx.gen(body).pipe(fx.provide(layer))


@pytest.fixture(params=BACKENDS)
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    return make_backend(request, tmp_path)


@testing.live
def test_sql_requests_for_address_matches_exactly_and_ignores_the_shard(backend: Backend):
    """requestsForAddress matches type, id and tag exactly and ignores the shard"""

    def body(env: Env) -> Body:
        storage = env.storage

        def save(id: str, **options: Any) -> fx.Effect[Any, Any, Any]:
            payload: Any = {"id": id} if "rpc" in options else LongKeyPayload(id=id)
            chosen: dict[str, Any] = {
                "rpc": LongKeyRpc,
                "payload": payload,
                "entity_type": "Workflow/Child",
                "entity_id": "Id",
                **options,
            }
            return make_request(**chosen).tap(storage.save_request)

        long_id = "long-key-" * 50
        unprocessed = yield from save(long_id)
        processed = yield from save("short-key")
        yield from storage.save_reply((yield from make_reply(processed)))
        yield from save("other-shard", shard=shard_id.make("default", 2))
        # Collations may ignore case, accents or trailing spaces.
        for tag in ("OtherTag", "longkeyrpc", "LongKeyRpc "):
            yield from save(f"tag {tag}", rpc=make_rpc(tag, payload=S.Struct(_TextId)))
        for entity_type in ("Workflow/child", "Workflow/Child "):
            yield from save(f"type {entity_type}", entity_type=entity_type)
        for entity_id in ("id", "Íd", "Id "):
            yield from save(f"id {entity_id}", entity_id=entity_id)

        found = yield from storage.requests_for_address(
            address=unprocessed.envelope.address, tag=LongKeyRpc.tag
        )
        assert _ids(found) == sorted([long_id, "other-shard", "short-key"])

    yield from run(backend, body)


@pytest.fixture
def mysql_backend(request: pytest.FixtureRequest) -> Backend:
    pytest.importorskip("asyncmy")
    server = request.getfixturevalue("mysql_server")
    return Backend("mysql", lambda: mysql(server), fresh_prefix("rfa"))


@testing.live
def test_save_request_gives_a_duplicate_under_repeatable_read(mysql_backend: Backend):
    """saveRequest returns Duplicate under REPEATABLE READ when another tx commits the same primary key"""  # noqa: E501

    def body(env: Env) -> Body:
        storage = env.storage
        rows = yield from env.sql("SELECT @@transaction_isolation AS isolation")
        assert rows[0]["isolation"] == "REPEATABLE-READ"
        make = make_request(rpc=PrimaryKeyTest, payload=PrimaryKeyPayload(id=123))
        first = yield from make
        second = yield from make
        second_read = yield from fx.Latch.make()
        first_committed = yield from fx.Latch.make()

        def save(request: Any, before: fx.Effect[Any]) -> fx.Effect[Any, Any]:
            def body() -> Generator[fx.Effect[Any, Any, Any], Any, Any]:
                envelope = request.envelope
                existing = yield from storage.request_id_for_primary_key(
                    address=envelope.address, tag=envelope.tag, id="123"
                )
                assert existing is None
                yield from before
                return (yield from storage.save_request(request))

            return storage.with_transaction(fx.gen(body))

        a = yield from (
            save(first, second_read.wait())
            .tap(lambda _: first_committed.open())
            .fork(start_immediately=True)
        )
        b = yield from save(second, second_read.open().and_then(first_committed.wait())).fork(
            start_immediately=True
        )
        assert isinstance((yield from a.join().timeout("10 seconds")), SaveSuccess)
        saved = yield from b.join().timeout("10 seconds")
        assert isinstance(saved, SaveDuplicate)
        assert saved.original_id == first.envelope.request_id

    yield from run(mysql_backend, body)


@testing.live
def test_transactions_that_find_a_duplicate_can_reply_to_its_request(mysql_backend: Backend):
    """Not an Effect title: Effect locks every duplicate it reads, so transactions that found
    one and then saved a reply to its request deadlocked (57 of 150). A duplicate the plain
    read finds is read without a lock, as before."""

    def body(env: Env) -> Body:
        storage = env.storage

        def transact(again: Any, reply: Any) -> fx.Effect[Any, Any]:
            save: fx.Effect[Any, Any] = storage.save_request(again)
            reply_later = fx.sleep("3 millis").and_then(storage.save_reply(reply))
            return storage.with_transaction(save.flat_map(reply_later.as_))

        for id in range(10):
            make = make_request(rpc=StreamRpc, payload=PrimaryKeyPayload(id=id))
            first = yield from make
            yield from storage.save_request(first)
            transactions: list[fx.Effect[Any, Any]] = []
            for sequence in range(6):
                again = yield from make
                reply = yield from make_chunk_reply(first, sequence)
                transactions.append(transact(again, reply).exit())
            exits: list[Any] = yield from fx.all(transactions, concurrency="unbounded")
            failed = [exit for exit in exits if not isinstance(exit, fx.Success)]
            assert failed == []
            assert all(isinstance(exit.value, SaveDuplicate) for exit in exits)

    yield from run(mysql_backend, body)


@testing.live
def test_a_transaction_that_found_a_duplicate_does_not_block_its_reply(mysql_backend: Backend):
    """Not an Effect title: a transaction can wait for the reply to the duplicate it found,
    so it must not hold a lock that the save of that reply needs."""

    def body(env: Env) -> Body:
        storage = env.storage
        make = make_request(rpc=PrimaryKeyTest, payload=PrimaryKeyPayload(id=2))
        first = yield from make
        yield from storage.save_request(first)
        again = yield from make
        reply = yield from make_reply(first)
        found = yield from fx.Latch.make()
        replied = yield from fx.Latch.make()

        save: fx.Effect[Any, Any] = storage.save_request(again)
        transaction = yield from storage.with_transaction(
            save.tap(lambda _: found.open().and_then(replied.wait()))
        ).fork(start_immediately=True)
        yield from found.wait()
        stored = yield from storage.save_reply(reply).timeout_option("2 seconds")
        # Ends the transaction, so a blocked save can finish and the failure is the assertion's.
        yield from replied.open()
        assert isinstance((yield from transaction.join()), SaveDuplicate)
        assert stored == fx.Some(None), "the open transaction must not block the reply"

    yield from run(mysql_backend, body)
