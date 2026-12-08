"""A cluster workflow ``resume`` message crosses releases during a rolling
upgrade: a runner on 0.7.9 must decode the wakes this release writes (with
the child's workflow, a delivery time and an attempt), and this release must
decode the wakes 0.7.9 wrote. Both go through the JSON codec storage uses."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from pyfect import schema as S
from pyfect.cluster import deliver_at
from pyfect.cluster.cluster_workflow_engine._entities import ResumePayload, ResumeRpc
from pyfect.cluster.message import codec_for_json
from pyfect.rpc import make as make_rpc
from pyfect.schema import Class, String, Union, field
from pyfect.schema._undefined import Undefined


class ResumePayload079(Class, identifier="ResumePayload"):
    """``ResumePayload`` as 0.7.9 declares it."""

    childExecutionId: str | None = field(Union(String, Undefined), default=None)

    def primary_key(self) -> str:
        return self.childExecutionId or ""


ResumeRpc079 = make_rpc("resume", payload=ResumePayload079)


def _stored(rpc: Any, payload: object) -> object:
    """``payload`` as storage holds it: encoded by the JSON codec, through JSON text."""
    encoded = S.encode_unknown_sync(codec_for_json(rpc.payload_schema))(payload)
    return json.loads(json.dumps(encoded))


def _read(rpc: Any, stored: object) -> Any:
    return S.decode_unknown_sync(codec_for_json(rpc.payload_schema))(stored)


def test_a_0_7_9_runner_decodes_a_delayed_follow_up_wake():
    wake = ResumePayload(
        childExecutionId="child",
        childWorkflowName="Child",
        childShardGroup="group",
        deliverAt=datetime(2026, 12, 8, 12, 0, 0, 250_000, tzinfo=UTC),
        attempt=3,
    )
    assert _read(ResumeRpc079, _stored(ResumeRpc, wake)) == ResumePayload079(
        childExecutionId="child"
    )
    # Storage holds the wake back by the time the sender wrote, whichever release reads it.
    assert deliver_at.to_millis(wake) == 1_796_731_200_250


def test_a_0_7_9_runner_decodes_a_first_wake():
    wake = ResumePayload(childExecutionId="child", childWorkflowName="Child")
    assert _read(ResumeRpc079, _stored(ResumeRpc, wake)) == ResumePayload079(
        childExecutionId="child"
    )
    assert deliver_at.to_millis(wake) == 0


def test_this_release_decodes_wakes_0_7_9_wrote():
    assert _read(ResumeRpc, _stored(ResumeRpc079, ResumePayload079())) == ResumePayload()
    old = _read(ResumeRpc, _stored(ResumeRpc079, ResumePayload079(childExecutionId="child")))
    assert old == ResumePayload(childExecutionId="child")
    # Without the child's workflow, the wake resumes at once, as 0.7.9's did.
    assert old.childWorkflowName is None
    assert old.primary_key() == "child"
