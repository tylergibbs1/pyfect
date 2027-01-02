"""``ConfigError``: reading configuration failed."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from pyfect.config_provider import SourceError
from pyfect.errors import TaggedError
from pyfect.schema import SchemaError

_MESSAGE = "_message"


@dataclass(eq=False)
class ConfigError(TaggedError):
    """Configuration could not be read: the source failed (``SourceError``)
    or the data was missing or invalid (``SchemaError``). ``message`` is
    Effect's (``SchemaError(Expected string\\n  at ["PORT"])``); the bare
    text is ``error.cause.message``.

    ``message`` describes the cause the error was made with, and stays when
    ``cause`` is replaced. A subclass that wraps the cause passes the wrapped
    one to this constructor, or has a ``message`` property of its own."""

    cause: SourceError | SchemaError

    @property
    def message(self) -> str:
        kept = self.__dict__.get(_MESSAGE)
        return _describe(self.cause) if kept is None else kept

    def __setattr__(self, name: str, value: object) -> None:
        super().__setattr__(name, value)
        if name == "cause":
            # In ``__dict__``: a slot would rule out a subclass that is also an ``OSError``,
            # and a subclass may refuse attributes it does not know.
            self.__dict__.setdefault(_MESSAGE, _describe(value))

    def __reduce__(self) -> str | tuple[Any, ...]:
        rebuild, args, state = cast("tuple[Any, Any, dict[str, Any]]", super().__reduce__())
        message = state.pop(_MESSAGE, None)
        if message is None or message == _describe(self.cause):
            return rebuild, args, state
        return _rebuild_with_message, (rebuild, args, message), state


def _describe(cause: object) -> str:
    match cause:
        case SchemaError():
            return f"SchemaError({cause.message})"
        case SourceError(message=message):
            return f"SourceError: {message}"
        case _:
            return str(cause)


def _rebuild_with_message(
    rebuild: Callable[..., ConfigError], args: tuple[Any, ...], message: str
) -> ConfigError:
    error = rebuild(*args)
    error.__dict__[_MESSAGE] = message
    return error
