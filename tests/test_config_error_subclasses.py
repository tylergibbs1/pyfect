"""Subclasses of ``ConfigError`` that programs can define today: mixed with a built-in exception,
with a constructor that wraps the cause, and strict about their attributes or their state."""

from __future__ import annotations

import copy
import pickle
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

import pytest

from pyfect.config import ConfigError, SchemaError
from pyfect.config_provider import SourceError


def _pickled(error: ConfigError) -> ConfigError:
    restored: ConfigError = pickle.loads(pickle.dumps(error))
    return restored


_COPIES: tuple[Callable[[ConfigError], ConfigError], ...] = (copy.copy, copy.deepcopy, _pickled)


@pytest.mark.parametrize("base", [OSError, ImportError, SystemExit, StopIteration, SyntaxError])
def test_a_class_can_also_extend_an_exception_with_c_fields_in_either_order(base: Any) -> None:
    class First(ConfigError, base):
        pass

    # Its constructor is the builtin's, which sets no cause: only the class is checked.
    class Second(base, ConfigError):
        pass

    assert issubclass(First, base)
    assert issubclass(Second, ConfigError)


@dataclass(eq=False)
class _WrapsAfterInit(ConfigError):
    def __post_init__(self) -> None:
        self.cause = SourceError(f"prod: {self.cause.message}")


class _WrapsInInit(ConfigError):
    def __init__(self, cause: SourceError | SchemaError) -> None:
        super().__init__(cause)
        self.cause = SourceError(f"prod: {cause.message}")


@pytest.mark.parametrize("cls", [_WrapsAfterInit, _WrapsInInit])
def test_a_constructor_that_wraps_the_cause_shows_the_wrapped_one(cls: type[ConfigError]) -> None:
    error = cls(SourceError("disk gone"))
    assert error.message == str(error) == "SourceError: prod: disk gone"
    for copied in (make(error) for make in _COPIES):
        # A copy runs the constructor, which wraps the cause again.
        assert copied.message == str(copied) == "SourceError: prod: prod: disk gone"


class _StrictState(ConfigError):
    def __setstate__(self, state: dict[str, object] | None) -> None:
        assert not state, f"unknown state: {state}"


class _StrictAttributes(ConfigError):
    def __setattr__(self, name: str, value: object) -> None:
        if name not in {"cause", "__cause__", "__suppress_context__"}:
            raise AttributeError(name)
        super().__setattr__(name, value)


@pytest.mark.parametrize("cause", [SourceError("disk gone"), None])
@pytest.mark.parametrize("cls", [_StrictState, _StrictAttributes])
def test_a_strict_subclass_is_copied_after_its_cause_is_replaced(
    cls: type[ConfigError], cause: SourceError | None
) -> None:
    error = cls(SourceError("first"))
    error.cause = cast("Any", cause)
    for copied in (make(error) for make in _COPIES):
        assert type(copied) is cls
        assert copied.cause == cause
