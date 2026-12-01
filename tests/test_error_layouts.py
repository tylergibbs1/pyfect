"""No pyfect error class adds storage to its instances.

Python refuses a class with two bases that each do ("instance lay-out conflict"), so a
non-empty ``__slots__`` in a pyfect error breaks an app's ``class E(PyfectError, OSError)``
as it is defined. ``ConfigError`` once had such a slot on a branch.
"""

from __future__ import annotations

from _pyfect_modules import modules
from _subclasses import subclasses

from pyfect.errors import TaggedError, TimeoutException


def _adds_storage(cls: type) -> bool:
    return cls.__basicsize__ > max(base.__basicsize__ for base in cls.__bases__)


def test_no_error_class_adds_storage_to_its_instances() -> None:
    for _ in modules(skip_missing_extras=True):
        pass
    errors = {TaggedError} | {
        cls for cls in subclasses(TaggedError) if cls.__module__.split(".")[0] == "pyfect"
    }
    assert len(errors) > 100
    # Larger than the rest, but only by what the built-in ``TimeoutError`` (an ``OSError``) has.
    assert TimeoutException in errors
    assert TimeoutException.__basicsize__ == TimeoutError.__basicsize__ > TaggedError.__basicsize__
    assert [cls.__qualname__ for cls in errors if _adds_storage(cls)] == [], (
        "keep it in the instance's __dict__, not in __slots__"
    )


def test_a_slot_is_storage_and_a_builtin_base_s_fields_are_not() -> None:
    class Slotted(TaggedError):
        __slots__ = ("extra",)

    class Mixed(TaggedError, OSError):
        pass

    assert _adds_storage(Slotted)
    assert not _adds_storage(Mixed)
