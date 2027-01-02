"""Building YAML mappings, with YAML 1.1 merge keys (``<<``)."""

from __future__ import annotations

from typing import Final, cast

from pyfect.encoding._yaml_scalar import Fail, parse_key

_MAX_MERGED_KEYS: Final = 100_000


class MergeBudget:
    """The keys one document's merges may still copy: each merge of a chain copies all keys
    merged before it, so the copies can grow with the square of the input."""

    __slots__ = ("_remaining",)

    def __init__(self) -> None:
        self._remaining = _MAX_MERGED_KEYS

    def spend(self, keys: int, fail: Fail) -> None:
        self._remaining -= keys
        if self._remaining < 0:
            fail(f"YAML merge keys copy more than {_MAX_MERGED_KEYS} keys in one document")


class MappingBuilder:
    """A mapping read entry by entry: explicit keys take precedence over merged ones, and
    earlier merge sources over later ones."""

    __slots__ = ("_budget", "_merged", "output")

    def __init__(self, budget: MergeBudget) -> None:
        self.output: dict[str, object] = {}
        # Keys the merge key added, which an explicit key may still override.
        self._merged: set[str] | None = None
        self._budget = budget

    def add(self, source: str, value: object, fail: Fail) -> None:
        """The entry whose key is written ``source``. Only the plain spelling merges, so a
        quoted ``"<<"`` is an ordinary key."""
        if source == "<<":
            self._merge(value, fail)
            return
        key = parse_key(source)
        if key in self.output:
            if self._merged is None or key not in self._merged:
                fail(f"Duplicate key '{key}'")
            self._merged.discard(key)
        self.output[key] = value

    def _merge(self, value: object, fail: Fail) -> None:
        if self._merged is not None:
            fail("Duplicate key '<<'")
        self._merged = merged = set[str]()
        for source in cast("list[object]", value) if isinstance(value, list) else [value]:
            if not isinstance(source, dict):
                fail("Merge key values must be mappings")
            entries = cast("dict[str, object]", source)
            self._budget.spend(len(entries), fail)
            for key, item in entries.items():
                if key not in self.output:
                    self.output[key] = item
                    merged.add(key)
