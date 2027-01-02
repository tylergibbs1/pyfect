"""``EventLogService`` takes ``replay=``: one built without it could only fail later, when a
projection is first rebuilt."""

from typing import Any

import pytest

import pyfect as fx
from pyfect.eventlog import event_log as L


def _no_writes(_: object) -> fx.Effect[list[object]]:
    return fx.succeed([])


def _no_compaction(_: object) -> fx.Effect[list[L.CompactOutcome]]:
    return fx.succeed([])


def test_building_without_replay_is_refused() -> None:
    make: Any = L.EventLogService
    with pytest.raises(TypeError, match="replay"):
        make(_no_writes, fx.succeed([]), fx.void, fx.void, _no_compaction)


def test_replay_runs_what_the_service_was_built_with() -> None:
    replayed: list[object] = []
    service = L.EventLogService(
        _no_writes,
        fx.succeed([]),
        fx.void,
        fx.void,
        _no_compaction,
        replay=lambda groups: fx.sync(lambda: replayed.append(groups)),
    )
    fx.run_sync(service.replay().or_die())
    assert replayed == [None]
