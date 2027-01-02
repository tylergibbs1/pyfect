"""Reads the ``SKILL.md`` format that standalone and MCP skills share (Effect's
``internal/skillMarkdown.ts``)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Final, cast

from pyfect._json_value import JsonValue
from pyfect._stack import with_fresh_stack
from pyfect.encoding import yaml
from pyfect.result import Err, Ok, Result

_FRONTMATTER = re.compile("\ufeff?---\r?\n([\\s\\S]*?)\r?\n---[ \t]*(?:\r?\n|\\Z)")
_LEADING_NEWLINE = re.compile(r"\A\r?\n")
_MISSING: Final = "SKILL.md must begin with YAML frontmatter holding a mapping"
_MAX_VALUES: Final = 100_000
"""The most values the frontmatter may hold. JSON has no aliases, so a few lines of YAML
whose aliases repeat each other could otherwise become gigabytes."""


@dataclass(frozen=True, slots=True)
class SkillMarkdown:
    frontmatter: dict[str, JsonValue]
    instructions: str


class _TooManyValues(Exception):
    pass


class _ToJson:
    """A YAML value as JSON carries it: ``.inf`` and ``.nan`` become ``None``."""

    def __init__(self) -> None:
        self._left = _MAX_VALUES

    def mapping(self, value: dict[str, object]) -> dict[str, JsonValue]:
        return {key: self._value(item) for key, item in value.items()}

    def _sequence(self, value: list[object]) -> list[JsonValue]:
        return [self._value(item) for item in value]

    def _value(self, value: object) -> JsonValue:
        self._left -= 1
        if self._left < 0:
            raise _TooManyValues
        if isinstance(value, dict):
            return with_fresh_stack(lambda: self.mapping(cast("dict[str, object]", value)))
        if isinstance(value, list):
            return with_fresh_stack(lambda: self._sequence(cast("list[object]", value)))
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return cast("JsonValue", value)


def parse(markdown: str) -> Result[SkillMarkdown, str]:
    """The frontmatter of a ``SKILL.md`` and the instructions after it, or the reason it has
    no usable frontmatter."""
    found = _FRONTMATTER.match(markdown)
    if found is None:
        return Err(_MISSING)
    # With the opening fence, a YAML document marker, errors name lines of the file.
    parsed = yaml.parse(f"---\n{found[1]}")
    if isinstance(parsed, Err):
        return Err(f"SKILL.md has invalid YAML frontmatter: {parsed.error.message}")
    value = parsed.value
    if not isinstance(value, dict):
        return Err(_MISSING)
    try:
        frontmatter = _ToJson().mapping(cast("dict[str, object]", value))
    except _TooManyValues:
        return Err("SKILL.md frontmatter cannot be converted to JSON")
    instructions = _LEADING_NEWLINE.sub("", markdown[found.end() :], count=1)
    return Ok(SkillMarkdown(frontmatter, instructions))
