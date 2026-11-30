"""A shared child workflow across a rolling upgrade from pyfect 0.7.0. Not a port.

``fixtures/shared_child_suspended_on_0_7_0.sql`` is the dump of the SQLite database 0.7.0 left
after it ran two parents of one child on ``single_runner`` until all were suspended."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any, TypedDict

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.cluster import cluster_workflow_engine, single_runner
from pyfect.sql.client import SqlClient
from pyfect.workflow import Complete, durable_deferred, workflow

from ._sqlite import SQLITE_FILE, make_client

_DUMP = Path(__file__).parent / "fixtures" / "shared_child_suspended_on_0_7_0.sql"


class _Name(TypedDict):
    name: str


def _workflow(name: str) -> Any:
    return workflow.make(
        f"SharedUpgrade{name}",
        payload=S.Struct(_Name),
        success=S.String,
        idempotency_key=lambda payload: payload["name"],
    )


def _poll(wf: Any, execution_id: str) -> fx.Effect[Any]:
    return wf.poll(execution_id)


def _is_complete(result: object) -> bool:
    return isinstance(result, Complete)


def _id(wf: Any, name: str) -> fx.Effect[str]:
    return wf.execution_id({"name": name})


@testing.live
def test_parents_suspended_on_0_7_0(tmp_path: Path):
    """0.7.0 recorded only parent A, in the child's payload, so the child wakes A. B was never
    recorded: it registers when it next runs, which ``resume`` makes it do."""
    db = sqlite3.connect(tmp_path / SQLITE_FILE)
    db.executescript(_DUMP.read_text())
    db.close()

    gate = durable_deferred.make("SharedUpgrade/gate", success=S.String)
    child, parent = _workflow("Child"), _workflow("Parent")

    def run_parent(payload: _Name, _: str) -> Any:
        def named(value: object) -> str:
            return f"{payload['name']}:{value}"

        return child.execute({"name": "shared"}).map(named)

    def run_child(_: Any, __: str) -> Any:
        return gate.wait()

    engine = cluster_workflow_engine.layer.pipe(
        fx.layer.provide_merge(single_runner.layer(runner_storage_kind="memory"))
    )
    layer = fx.layer.merge(child.to_layer(run_child), parent.to_layer(run_parent)).pipe(
        fx.layer.provide_merge(engine)
    )

    def until_complete(wf: Any, execution_id: str) -> Generator[Any, Any, Any]:
        for _ in range(400):
            if _is_complete((yield from _poll(wf, execution_id))):
                break
            yield from fx.sleep("25 millis")
        return (yield from _poll(wf, execution_id))

    def program() -> Generator[fx.Effect[Any, Any, Any], Any]:
        child_id: str = yield from _id(child, "shared")
        a: str = yield from _id(parent, "A")
        b: str = yield from _id(parent, "B")
        token = gate.token_from_execution_id(workflow=child, execution_id=child_id)
        yield from gate.succeed(token=token, value="done")
        assert (yield from until_complete(child, child_id)) == Complete(fx.Success("done"))
        assert (yield from until_complete(parent, a)) == Complete(fx.Success("A:done"))
        yield from parent.resume(b)
        assert (yield from until_complete(parent, b)) == Complete(fx.Success("B:done"))

    client = fx.layer.effect(SqlClient, make_client(tmp_path))
    yield from fx.gen(program).pipe(fx.provide(layer.pipe(fx.layer.provide(client))))
