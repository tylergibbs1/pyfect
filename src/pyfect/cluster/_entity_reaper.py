"""Stops idle entities (Effect's ``internal/entityReaper``): every entity
manager with a finite idle time registers its entities, and a loop
removes those idle for longer, checking at least every five seconds while
any entity is active and sleeping on no timer while none is."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Never

from pyfect import layer as layer_
from pyfect._core import Effect
from pyfect.clock import Clock, ClockService, now_millis_unsafe, sleep
from pyfect.cluster._resource_map import ResourceMap
from pyfect.cluster.entity_address import EntityAddress
from pyfect.cluster.entity_id import EntityId
from pyfect.context import Tag
from pyfect.duration import millis
from pyfect.effect import gen, sync
from pyfect.latch import Latch
from pyfect.layer import Layer
from pyfect.scope import Scope, fork_scoped

if TYPE_CHECKING:
    from pyfect.cluster._entity_manager._state import EntityState


@dataclass(frozen=True, slots=True)
class _Registered:
    max_idle_millis: float
    servers: dict[EntityId, EntityState]
    entities: ResourceMap[EntityAddress, EntityState, Any]


class EntityReaperService:
    __slots__ = ("_latch", "_registered", "_resolution")

    def __init__(self, latch: Latch) -> None:
        self._latch = latch
        self._registered: list[_Registered] = []
        self._resolution = 30_000.0

    def register(
        self,
        *,
        max_idle_millis: float,
        servers: dict[EntityId, EntityState],
        entities: ResourceMap[EntityAddress, EntityState, Any],
    ) -> Effect[None]:
        """Remove the entities of ``servers`` idle for ``max_idle_millis``."""

        def run() -> None:
            self._resolution = max(min(self._resolution, max_idle_millis), 5000)
            self._registered.append(_Registered(max_idle_millis, servers, entities))

        return sync(run)

    def wake_unsafe(self) -> None:
        """Resume checking after an entity activates; the loop sleeps no
        more once every registered entity has gone."""
        self._latch.open_unsafe()

    def _loop(self) -> Effect[Never]:
        @gen
        def loop():
            clock = yield from Clock()
            while True:
                yield from self._latch.wait()
                yield from sleep(millis(self._resolution))
                now = now_millis_unsafe(clock)
                for registered in list(self._registered):
                    for state in list(registered.servers.values()):
                        if not _is_idle(state, now, registered.max_idle_millis):
                            continue
                        # Recheck when the entry is detached, as a request may have arrived since.
                        yield from registered.entities.remove_ignore(
                            state.address, _still_idle(state, clock, registered.max_idle_millis)
                        ).fork()
                # Check and close without yielding, so no activation's wake is lost.
                if all(not registered.servers for registered in self._registered):
                    self._latch.close_unsafe()

        return loop


def _is_idle(state: EntityState, now: float, max_idle_millis: float) -> bool:
    return (
        state.keep_alive_request_id is None
        and not state.active_requests
        and now - state.last_active_check >= max_idle_millis
    )


def _still_idle(
    state: EntityState, clock: ClockService, max_idle_millis: float
) -> Callable[[EntityState], bool]:
    def check(current: EntityState) -> bool:
        return current is state and _is_idle(state, now_millis_unsafe(clock), max_idle_millis)

    return check


class EntityReaper(Tag[EntityReaperService], key="effect/cluster/EntityReaper"):
    """The idle-entity reaper of this runner."""


@gen
def make():
    reaper = EntityReaperService(Latch())
    yield from fork_scoped(reaper._loop())  # pyright: ignore[reportPrivateUsage]
    return reaper


make_effect: Effect[EntityReaperService, Never, Scope] = make

layer: Layer[EntityReaper] = layer_.effect(EntityReaper, make_effect)

__all__ = ["EntityReaper", "EntityReaperService", "layer", "make_effect"]
