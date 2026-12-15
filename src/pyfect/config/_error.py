"""``ConfigError``: reading configuration failed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from pyfect.config_provider import SourceError
from pyfect.errors import TaggedError
from pyfect.schema import SchemaError


@dataclass(eq=False)
class ConfigError(TaggedError):
    """Configuration could not be read: the source failed (``SourceError``)
    or the data was missing or invalid (``SchemaError``). ``message`` is
    Effect's (``SchemaError(Expected string\\n  at ["PORT"])``), written when
    the error is made, so replacing ``cause`` later does not change it; the
    bare text is ``error.cause.message``."""

    __slots__ = ("_message",)  # Not in ``vars``: Effect's is not enumerable.

    cause: SourceError | SchemaError

    def __post_init__(self) -> None:
        self._message = _describe(self.cause)

    @property
    def message(self) -> str:
        return self._message

    def __reduce__(self) -> str | tuple[Any, ...]:
        # A copy is made from the cause as it is now, then given this message.
        reduced = cast("tuple[object, object, dict[str, object]]", super().__reduce__())
        make, args, state = reduced
        return (make, args, {**state, "_message": self._message})


def _describe(cause: object) -> str:
    match cause:
        case SchemaError():
            return f"SchemaError({cause.message})"
        case SourceError(message=message):
            return f"SourceError: {message}"
        case _:  # A copy of an error whose cause was replaced.
            return str(cause)
