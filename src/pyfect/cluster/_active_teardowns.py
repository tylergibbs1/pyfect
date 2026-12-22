"""Which entities, shards and entity types a runner is tearing down
(Effect's ``internal/activeTeardowns``): an interrupt that comes from such a
teardown is the runner's, not the caller's, so it does not cancel the
persisted requests made inside."""

from __future__ import annotations

import threading

from pyfect._core import Effect
from pyfect.cluster.entity_address import EntityAddress
from pyfect.cluster.shard_id import ShardId
from pyfect.context import Tag
from pyfect.effect import suspend, sync


def _entity_key(address: EntityAddress) -> str:
    return f"entity:{address.entity_type}:{address.entity_id}:{address.shard_id}"


def _shard_key(shard_id: ShardId) -> str:
    return f"shard:{shard_id}"


def _entity_type_key(entity_type: str) -> str:
    return f"type:{entity_type}"


class ActiveTeardowns:
    """The teardowns in progress on one ``Sharding`` instance. Keys are
    reference counted, so overlapping holders compose."""

    __slots__ = ("_counts", "_lock")

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()
        """Held around each change of ``_counts``: runs on several threads can share an
        instance's clients."""

    def _acquire(self, key: str) -> None:
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + 1

    def _release(self, key: str) -> None:
        with self._lock:
            n = self._counts.get(key, 0)
            if n > 1:
                self._counts[key] = n - 1
            elif n == 1:
                del self._counts[key]

    def _around[A, E, R](self, key: str, effect: Effect[A, E, R]) -> Effect[A, E, R]:
        def body() -> Effect[A, E, R]:
            self._acquire(key)
            return effect.ensuring(sync(lambda: self._release(key)))

        return suspend(body)

    def acquire_entity(self, address: EntityAddress) -> None:
        self._acquire(_entity_key(address))

    def release_entity(self, address: EntityAddress) -> None:
        self._release(_entity_key(address))

    def acquire_entity_type(self, entity_type: str) -> None:
        self._acquire(_entity_type_key(entity_type))

    def release_entity_type(self, entity_type: str) -> None:
        self._release(_entity_type_key(entity_type))

    def around_entity[A, E, R](
        self, address: EntityAddress, effect: Effect[A, E, R]
    ) -> Effect[A, E, R]:
        return self._around(_entity_key(address), effect)

    def around_shard[A, E, R](self, shard_id: ShardId, effect: Effect[A, E, R]) -> Effect[A, E, R]:
        return self._around(_shard_key(shard_id), effect)

    def around_entity_type[A, E, R](
        self, entity_type: str, effect: Effect[A, E, R]
    ) -> Effect[A, E, R]:
        return self._around(_entity_type_key(entity_type), effect)

    def is_active(self, address: EntityAddress) -> bool:
        """Whether the entity, its shard or its type is held."""
        return (
            _entity_key(address) in self._counts
            or _shard_key(address.shard_id) in self._counts
            or _entity_type_key(address.entity_type) in self._counts
        )

    def is_shard_active(self, shard_id: ShardId) -> bool:
        return _shard_key(shard_id) in self._counts


class CurrentActiveTeardowns(Tag[ActiveTeardowns], key="effect/cluster/ActiveTeardowns"):
    """The teardowns of the ``Sharding`` instance that runs the current entity or
    singleton, which may call through the client of another instance."""
