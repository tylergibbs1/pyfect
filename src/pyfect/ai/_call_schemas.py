"""Schemas made from a tool's, kept on the tool so their codecs are derived once."""

from collections.abc import Callable

from pyfect import schema as S
from pyfect.ai.tool import AnyTool


def derived_schema(
    tool: AnyTool, kind: str, source: S.Top, make: Callable[[S.Top], S.Top]
) -> S.Top:
    """``make(source)``, made once per ``tool`` and ``kind`` while ``source`` is the same
    schema: codecs are memoized by node, and the tool outlives the runs of its toolkit."""
    memo = tool._derived_schemas  # pyright: ignore[reportPrivateUsage]
    found = memo.get(kind)
    if found is None or found[0] is not source:
        found = memo[kind] = (source, make(source))
    return found[1]
