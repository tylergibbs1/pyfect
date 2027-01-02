"""The names and attributes of RPC spans (Effect's ``rpc/internal/tracing``)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pyfect.context import Context, Reference


@dataclass(frozen=True, slots=True)
class GroupTracingService:
    """``namespace`` qualifies a group's methods as ``<namespace>/<tag>``, in
    ``rpc.method`` and in the span names; ``attributes`` are on each of its
    client and server spans."""

    namespace: str
    attributes: Mapping[str, object]


class GroupTracing(
    Reference[GroupTracingService | None], key="effect/rpc/internal/tracing/GroupTracing"
):
    """How the spans of a group's RPCs are qualified, annotated on the group;
    ``None`` (not at all) by default."""

    @classmethod
    def default(cls) -> GroupTracingService | None:
        return None


class RpcSpans:
    """The spans of one client or server of a group."""

    __slots__ = ("_attributes", "_group", "_prefix")

    def __init__(
        self, annotations: Context[Any], prefix: str | None, attributes: Mapping[str, object]
    ) -> None:
        """``annotations`` are the group's. ``attributes`` override the
        defaults, and the group's own override both."""
        self._group = annotations.get_unsafe(GroupTracing)
        self._prefix = prefix
        self._attributes = attributes

    def _method(self, tag: str) -> str:
        return tag if self._group is None else f"{self._group.namespace}/{tag}"

    def name(self, tag: str) -> str:
        """The name of the spans of the RPC ``tag``."""
        method = self._method(tag)
        return method if self._prefix is None else f"{self._prefix}.{method}"

    def attributes(self, tag: str) -> dict[str, object]:
        """The attributes of the spans of the RPC ``tag``."""
        return {
            "rpc.system.name": "effect_rpc",
            "rpc.method": self._method(tag),
            **self._attributes,
            **({} if self._group is None else self._group.attributes),
        }


__all__ = ["GroupTracing", "GroupTracingService", "RpcSpans"]
