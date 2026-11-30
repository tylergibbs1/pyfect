"""The lifetime of an entity's activation (Effect's
``internal/entityActivation``): its scope, closed when the entity is torn
down, and the latch that opens when it retires."""

from __future__ import annotations

from pyfect.context import Tag
from pyfect.latch import Latch
from pyfect.scope import CloseableScope


class CurrentActivationScope(
    Tag[CloseableScope], key="effect/cluster/internal/CurrentActivationScope"
):
    """The scope of the running entity's activation."""


class CurrentRetirementLatch(Tag[Latch], key="effect/cluster/internal/CurrentRetirementLatch"):
    """Opens when the activation retires and stops accepting new requests."""


__all__ = ["CurrentActivationScope", "CurrentRetirementLatch"]
