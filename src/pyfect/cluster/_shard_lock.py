"""How often shard locks are refreshed (Effect's ``internal/shardLock``), and
what a refresh is for."""

from __future__ import annotations

from pyfect.cluster.sharding_config import ShardingConfigService
from pyfect.context import Reference
from pyfect.duration import Duration


def effective_interval(config: ShardingConfigService) -> Duration:
    """The refresh interval, at most a third of the lock expiration."""
    return min(config.shard_lock_refresh_interval, config.shard_lock_expiration.divide_unsafe(3))


class LockCheck(Reference[bool], key="effect/cluster/RunnerStorage/LockCheck"):
    """Whether ``RunnerStorage.refresh`` only checks the locks of a shard
    before a persisted reply is stored, so it need not write the runner's
    heartbeat (Effect's ``heartbeat: false`` option). In the context, it
    reaches the SQL storage through any storage wrapped around it, and
    storages with a two-argument ``refresh`` keep working."""

    @classmethod
    def default(cls) -> bool:
        return False


__all__ = ["LockCheck", "effective_interval"]
