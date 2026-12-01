"""``ConfigError``: reading configuration failed."""

from __future__ import annotations

from dataclasses import dataclass

from pyfect.config_provider import SourceError
from pyfect.errors import TaggedError
from pyfect.schema import SchemaError


@dataclass(eq=False)
class ConfigError(TaggedError):
    """Configuration could not be read: the source failed (``SourceError``)
    or the data was missing or invalid (``SchemaError``). ``message`` is
    Effect's (``SchemaError(Expected string\\n  at ["PORT"])``), and stays
    that of the last such ``cause`` while ``cause`` is anything else; the
    bare text is ``error.cause.message``."""

    cause: SourceError | SchemaError

    def __setattr__(self, name: str, value: object) -> None:
        if name != "cause":
            super().__setattr__(name, value)
            return
        own = vars(self)
        before = own.get("cause")
        last = None if _is_valid(value) else _last_message(before)
        super().__setattr__(name, value)
        if _is_valid(before) or _is_valid(value):
            own.pop(_LAST, None)
        # In ``__dict__``, not a slot: a class with a slot can't be mixed with ``OSError``.
        if last is not None:
            own[_LAST] = last

    @property
    def message(self) -> str:
        cause = self.cause
        kept: str | None = vars(self).get(_LAST)
        return _describe(cause) if kept is None or _is_valid(cause) else kept


_LAST = "_last_message"
"""The key of the message kept while ``cause`` is neither error; no other error has it."""


def _is_valid(cause: object) -> bool:
    return isinstance(cause, (SourceError, SchemaError))


def _last_message(cause: object) -> str | None:
    if not isinstance(cause, (SourceError, SchemaError)):
        return None
    try:
        return _describe(cause)
    except Exception:  # A cause's own ``message`` failed: replacing the cause must not.
        return None


def _describe(cause: SourceError | SchemaError) -> str:
    match cause:
        case SchemaError():
            return f"SchemaError({cause.message})"
        case SourceError(message=message):
            return f"SourceError: {message}"
