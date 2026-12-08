"""An ``EventLogService`` built without ``replay=`` warns that the argument becomes
required in 0.8.0, and its ``replay()`` dies, so the trap shows up where the service is
built rather than when a projection is first rebuilt."""

import warnings

import pytest

import pyfect as fx
from pyfect.eventlog import event_log as L


def _no_writes(_: object) -> fx.Effect[list[object]]:
    return fx.succeed([])


def _no_compaction(_: object) -> fx.Effect[list[L.CompactOutcome]]:
    return fx.succeed([])


def test_building_without_replay_warns_and_its_replay_dies() -> None:
    with pytest.warns(DeprecationWarning, match=r"replay becomes required in 0\.8\.0"):
        service = L.EventLogService(_no_writes, fx.succeed([]), fx.void, fx.void, _no_compaction)  # pyright: ignore[reportDeprecated]
    exit = fx.run_sync_exit(service.replay())
    assert isinstance(exit, fx.Failure)
    assert isinstance(exit.cause.squash(), NotImplementedError)


def test_building_with_replay_does_not_warn() -> None:
    replayed: list[object] = []
    with warnings.catch_warnings():
        warnings.simplefilter("error")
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
