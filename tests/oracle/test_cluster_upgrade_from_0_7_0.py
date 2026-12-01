"""Rolling upgrades from pyfect 0.7.0: a database it wrote, and its reply writes beside this
version's. Not ports of Effect tests.

``fixtures/workflows_suspended_on_0_7_0.sql`` is the dump of the SQLite database 0.7.0 left
after it ran the workflows below on ``single_runner`` until all three were suspended."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any, TypedDict

import pytest

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import cluster_workflow_engine, single_runner
from pyfect.cluster.reply import Chunk
from pyfect.sql.client import SqlClient
from pyfect.workflow import Complete, activity, durable_deferred, workflow

from ._cluster_messages import (
    PrimaryKeyPayload,
    StreamRpc,
    make_chunk_reply,
    make_reply,
    make_request,
)
from ._sql_storage_backends import BACKENDS, Backend, Env, make_backend, run
from ._sqlite import SQLITE_FILE, make_client

_DUMP = Path(__file__).parent / "fixtures" / "workflows_suspended_on_0_7_0.sql"


class _Empty(TypedDict):
    pass


def _workflow(name: str) -> Any:
    return workflow.make(
        f"Upgrade{name}",
        payload=S.Struct(_Empty),
        success=S.String,
        idempotency_key=lambda _: "one",
    )


@testing.live
def test_workflows_suspended_on_0_7_0_resume(tmp_path: Path):
    """A parent waiting on a deferred, a discarded child and an awaited child at once (what
    Effect #10844 and #10847 start differently) finishes, and no finished activity reruns."""
    db = sqlite3.connect(tmp_path / SQLITE_FILE)
    db.executescript(_DUMP.read_text())
    db.close()

    ran: list[str] = []
    gates = {
        name: durable_deferred.make(f"Upgrade/{name}", success=S.String)
        for name in ("parent", "child", "detached")
    }
    parent, child, detached = _workflow("Parent"), _workflow("Child"), _workflow("Detached")
    flows = {"parent": parent, "child": child, "detached": detached}

    def step(name: str) -> Any:
        def execute() -> str:
            ran.append(name)
            return name

        return activity.make(name=name, success=S.String, execute=fx.sync(execute))

    def waits(name: str) -> Any:
        def handler(_: Any, __: str) -> Any:
            @fx.gen
            def body():
                yield from step(f"{name}-before")
                got = yield from gates[name].wait()
                yield from step(f"{name}-after")
                return got

            return body

        return handler

    def parent_handler(_: Any, __: str) -> Any:
        @fx.gen
        def body():
            yield from step("parent-before")
            got: Any = yield from fx.all(
                gates["parent"].wait(),
                detached.execute({}, discard=True),
                child.execute({}),
                concurrency="unbounded",
            )
            yield from step("parent-after")
            return f"{got[0]}/{got[2]}"

        return body

    engine = cluster_workflow_engine.layer.pipe(
        fx.layer.provide_merge(single_runner.layer(runner_storage_kind="memory"))
    )
    layer = fx.layer.merge(
        parent.to_layer(parent_handler),
        child.to_layer(waits("child")),
        detached.to_layer(waits("detached")),
    ).pipe(fx.layer.provide_merge(engine))

    def program() -> Generator[fx.Effect[Any, Any, Any], Any]:
        ids: dict[str, str] = {}
        for name, wf in flows.items():
            ids[name] = yield from wf.execution_id({})
            token = gates[name].token_from_execution_id(workflow=wf, execution_id=ids[name])
            yield from gates[name].succeed(token=token, value=f"{name}!")
        results: dict[str, Any] = {}
        for name, wf in flows.items():
            for _ in range(400):
                results[name] = yield from wf.poll(ids[name])
                if isinstance(results[name], Complete):
                    break
                yield from fx.sleep("25 millis")
        assert results == {
            "parent": Complete(fx.Success("parent!/child!")),
            "child": Complete(fx.Success("child!")),
            "detached": Complete(fx.Success("detached!")),
        }
        assert sorted(ran) == ["child-after", "detached-after", "parent-after"]

    client = fx.layer.effect(SqlClient, make_client(tmp_path))
    yield from fx.gen(program).pipe(fx.provide(layer.pipe(fx.layer.provide(client))))


@pytest.fixture(params=BACKENDS)
def backend(request: pytest.FixtureRequest, tmp_path: Path) -> Backend:
    return make_backend(request, tmp_path)


def _save_as_0_7_0(env: Env, encoded: Any, reply: Any) -> fx.Effect[Any, Any]:
    """0.7.0's statements for saving a reply: no lock on the request first."""
    sql = env.sql
    id = str(reply.id)
    request_id = str(reply.request_id)
    row: dict[str, object] = {"id": id, "request_id": request_id}
    if isinstance(reply, Chunk):
        row |= {"kind": None, "payload": json.dumps([None]), "sequence": reply.sequence}
        update = sql("UPDATE {} SET last_reply_id = {} WHERE id = {}", env.messages, id, request_id)
    else:
        exit = json.dumps({"_tag": "Success", "value": None})
        row |= {"kind": encoded.kind_with_exit, "payload": exit, "sequence": None}
        update = sql(
            "UPDATE {} SET processed = {}, last_reply_id = {} WHERE request_id = {}",
            env.messages,
            encoded.true,
            id,
            request_id,
        )
    replies = sql.identifier(f"{env.prefix}_replies")
    insert = sql("INSERT INTO {} {}", replies, sql.insert(row))
    return sql.with_transaction(update.unprepared.and_then(insert))


@pytest.mark.parametrize("beside_0_7_0", [False, True], ids=["this version", "beside 0.7.0"])
@testing.live
def test_replies_to_different_requests_saved_at_once_do_not_deadlock(
    backend: Backend, beside_0_7_0: bool
):
    """Effect #10985 locks the request before saving a reply; 0.7.0 doesn't, and a rolling
    upgrade runs both on one database. On SQL Server an exit's update by request id scanned
    the small table, waiting for other requests' rows while holding its own."""

    def body(env: Env) -> Generator[fx.Effect[Any, Any, Any], Any]:
        encoded = yield from env.encoded()

        def save(reply: Any, *, old: bool) -> fx.Effect[Any, Any]:
            if old and beside_0_7_0:
                return _save_as_0_7_0(env, encoded, reply.reply)
            return env.storage.save_reply(reply)

        writes: list[fx.Effect[Any, Any]] = []
        requests: list[Any] = []
        for id in range(8):
            request = yield from make_request(rpc=StreamRpc, payload=PrimaryKeyPayload(id=id))
            yield from env.storage.save_request(request)
            requests.append(request)
            writes.append(save((yield from make_chunk_reply(request, 0)), old=True))
            writes.append(save((yield from make_chunk_reply(request, 1)), old=False))
            writes.append(save((yield from make_reply(request)), old=id % 2 == 0))
        yield from fx.for_each(writes, lambda write: write, concurrency="unbounded")
        for request in requests:
            found = yield from env.sql(
                "SELECT id FROM {} WHERE request_id = {}",
                env.sql.identifier(f"{env.prefix}_replies"),
                str(request.envelope.request_id),
            )
            assert len(found) == 3

    yield from run(backend, body)


@testing.live
def test_a_late_reply_from_0_7_0_is_stored_and_never_deleted(backend: Backend):
    """Effect #10985 is complete once every runner has it. 0.7.0 doesn't check for the request,
    so it still stores a reply ``delete_processed`` left without one, and as that finds replies
    by their request, it never deletes it."""

    def body(env: Env) -> Generator[fx.Effect[Any, Any, Any], Any]:
        encoded = yield from env.encoded()
        request = yield from make_request(rpc=StreamRpc, payload=PrimaryKeyPayload(id=1))
        delete = env.storage.delete_processed(
            entity_type="test", completed_before=float("inf"), limit=100
        )
        replies = env.sql(
            "SELECT id FROM {} WHERE request_id = {}",
            env.sql.identifier(f"{env.prefix}_replies"),
            str(request.envelope.request_id),
        )
        yield from env.storage.save_request(request)
        yield from env.storage.save_reply((yield from make_reply(request)))
        assert (yield from delete) == 1

        yield from env.storage.save_reply((yield from make_chunk_reply(request, 0)))
        assert len((yield from replies)) == 0
        late = yield from make_chunk_reply(request, 0)
        yield from _save_as_0_7_0(env, encoded, late.reply)
        assert len((yield from replies)) == 1
        assert (yield from delete) == 0
        assert len((yield from replies)) == 1

    yield from run(backend, body)
