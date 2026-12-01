"""``ConfigError.message`` follows a ``SourceError`` or ``SchemaError`` cause, as it always did.
While ``cause`` is anything else it stays that of the last such cause (part of Effect #10939,
where it stays the first cause's), so each way of showing or copying the error says what
went wrong."""

from __future__ import annotations

import copy
import logging
import pickle
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass, fields, replace
from typing import Any, cast

import pytest

from pyfect.config import ConfigError, Pointer, SchemaError
from pyfect.config_provider import SourceError
from pyfect.logger._text import to_json
from pyfect.schema.issue import MissingKey

_MISSING = 'SchemaError(Missing key\n  at ["PORT"])'


def _pickled(error: ConfigError) -> ConfigError:
    restored: ConfigError = pickle.loads(pickle.dumps(error))
    return restored


_COPIES: dict[str, Callable[[ConfigError], ConfigError]] = {
    "copy": copy.copy,
    "deepcopy": copy.deepcopy,
    "pickle": _pickled,
}


def _error() -> ConfigError:
    return ConfigError(SchemaError(Pointer(("PORT",), MissingKey(None))))


def _without_cause() -> ConfigError:
    error = _error()
    error.cause = cast("Any", None)
    return error


def test_str_and_the_traceback_keep_the_message_without_the_cause() -> None:
    error = _without_cause()
    assert str(error) == _MISSING
    assert "".join(traceback.format_exception_only(error)).endswith(f"ConfigError: {_MISSING}\n")


def test_a_log_record_keeps_the_message_without_the_cause(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logging.getLogger("test_config_error").error("failed: %s", _without_cause())
    assert caplog.messages == [f"failed: {_MISSING}"]


def test_the_message_follows_a_new_valid_cause_and_one_edited_in_place() -> None:
    error = _error()
    cause = SourceError("disk gone")
    error.cause = cause
    assert error.message == str(error) == "SourceError: disk gone"
    cause.message = "disk back"
    assert error.message == "SourceError: disk back"
    assert list(vars(error)) == ["cause"]


def test_the_message_kept_is_the_last_valid_causes_as_it_was_when_replaced() -> None:
    error = _without_cause()
    assert error.message == _MISSING
    second = SourceError("second")
    error.cause = second
    assert error.message == "SourceError: second"
    assert list(vars(error)) == ["cause"]
    second.message = "edited"
    error.cause = cast("Any", None)
    assert error.message == "SourceError: edited"
    error.cause = cast("Any", 5)
    assert error.message == "SourceError: edited"


@pytest.mark.parametrize("cause", [None, 5, ValueError("v")])
def test_without_a_valid_cause_ever_the_fields_are_shown(cause: Any) -> None:
    error = _WithField(cause, hint="x")
    assert cast("object", error.message) is None
    assert str(error) == f"cause={cause!r}, hint='x'"
    assert list(vars(error)) == ["cause", "hint"]


class _Fails(SourceError):
    def __getattribute__(self, name: str) -> Any:
        if name == "message":
            raise RuntimeError("no message")
        return super().__getattribute__(name)


def test_a_cause_whose_message_fails_can_be_replaced_and_leaves_no_older_message() -> None:
    error = ConfigError(SourceError("first"))
    error.cause = cast("Any", None)
    error.cause = _Fails("x")
    error.cause = cast("Any", None)
    assert error.cause is None
    assert cast("object", error.message) is None
    assert list(vars(error)) == ["cause"]


@pytest.mark.parametrize("name", sorted(_COPIES))
def test_a_copy_keeps_the_message_without_the_cause(name: str) -> None:
    copied = _COPIES[name](_without_cause())
    assert copied.cause is None
    assert copied.message == _MISSING


@pytest.mark.parametrize("name", sorted(_COPIES))
def test_a_copy_of_an_unchanged_error_keeps_its_cause_and_message(name: str) -> None:
    error = ConfigError(SourceError("disk gone"))
    copied = _COPIES[name](error)
    assert copied == error
    assert copied.message == "SourceError: disk gone"


def test_replace_makes_a_new_error_whose_message_is_the_new_causes() -> None:
    assert replace(_error(), cause=SourceError("x")).message == "SourceError: x"


def test_the_kept_message_is_listed_only_while_the_cause_is_invalid() -> None:
    error = _error()
    cause = error.cause
    assert [f.name for f in fields(error)] == ["cause"]
    assert vars(error) == {"cause": cause}
    assert to_json(error).keys() == {"cause", "name", "message"}
    error.cause = cast("Any", None)
    assert vars(error) == {"cause": None, "_last_message": _MISSING}
    assert repr(error) == "ConfigError(cause=None)"
    error.cause = cause
    assert vars(error) == {"cause": cause}


def test_an_error_with_a_valid_cause_is_pickled_as_0_7_0_does() -> None:
    error = _error()
    error.cause = SourceError("disk gone")
    assert pickle.dumps(error, protocol=4) == _PICKLED_BY_0_7_0


@dataclass(eq=False)
class _OwnPostInit(ConfigError):
    hint: str = "none"

    def __post_init__(self) -> None:
        self.hint = self.hint.upper()


@dataclass(eq=False)
class _WithField(ConfigError):
    hint: str = "none"


class _OwnInit(ConfigError):
    def __init__(self, cause: SourceError) -> None:
        self.cause = cause


_SUBCLASSES: dict[str, Callable[[SourceError], ConfigError]] = {
    "own __post_init__": _OwnPostInit,
    "another field": _WithField,
    "own __init__": _OwnInit,
}


@pytest.mark.parametrize("name", sorted(_SUBCLASSES))
def test_a_subclass_has_its_message_whichever_constructor_it_runs(name: str) -> None:
    error = _SUBCLASSES[name](SourceError("disk gone"))
    assert error.message == "SourceError: disk gone"
    assert str(error) == "SourceError: disk gone"


@pytest.mark.parametrize("name", sorted(_SUBCLASSES))
@pytest.mark.parametrize("how", sorted(_COPIES))
def test_a_copied_subclass_keeps_its_fields_and_message(name: str, how: str) -> None:
    error = _SUBCLASSES[name](SourceError("disk gone"))
    copied = _COPIES[how](error)
    assert type(copied) is type(error)
    assert copied == error
    assert copied.message == "SourceError: disk gone"


@pytest.mark.parametrize("name", sorted(_SUBCLASSES))
def test_a_subclass_keeps_its_message_without_the_cause(name: str) -> None:
    error = _SUBCLASSES[name](SourceError("disk gone"))
    error.cause = cast("Any", None)
    assert error.message == "SourceError: disk gone"


_LAID_OUT: tuple[type[Exception | SystemExit], ...] = (
    OSError,
    ImportError,
    SystemExit,
    StopIteration,
    SyntaxError,
)
"""Exceptions with fields in C, which a class can be mixed with only if it has none itself."""


def _combined(base: Any, monkeypatch: pytest.MonkeyPatch, *, field: bool) -> Any:
    """``ConfigError`` mixed with ``base``, under a name that pickle finds."""
    if field:

        @dataclass(eq=False)
        class WithField(ConfigError, base):
            hint: str = "none"

        made: Any = WithField
    else:

        class Plain(ConfigError, base):
            pass

        made = Plain
    made.__qualname__ = "_Combined"
    monkeypatch.setattr(sys.modules[__name__], "_Combined", made, raising=False)
    return made


@pytest.mark.parametrize("base", _LAID_OUT)
def test_a_class_can_also_extend_an_exception_with_c_fields_in_either_order(base: Any) -> None:
    class First(ConfigError, base):
        pass

    # Its constructor is the builtin's, which sets no cause: only the class is checked.
    class Second(base, ConfigError):
        pass

    assert issubclass(First, base)
    assert issubclass(Second, ConfigError)


@pytest.mark.parametrize("field", [False, True])
@pytest.mark.parametrize("base", _LAID_OUT)
def test_a_class_that_extends_one_too_is_made_and_copied(
    base: Any, field: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = _combined(base, monkeypatch, field=field)(SourceError("disk gone"))
    assert error.message == "SourceError: disk gone"
    for how in _COPIES.values():
        copied = how(error)
        assert type(copied) is type(error)
        assert copied == error
        assert copied.message == "SourceError: disk gone"


@pytest.mark.parametrize("field", [False, True])
@pytest.mark.parametrize("base", _LAID_OUT)
def test_a_class_that_extends_one_too_keeps_its_message_without_the_cause(
    base: Any, field: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = _combined(base, monkeypatch, field=field)(SourceError("disk gone"))
    error.cause = None
    assert error.message == "SourceError: disk gone"
    for how in _COPIES.values():
        assert how(error).message == "SourceError: disk gone"


@pytest.mark.parametrize("name", sorted(_SUBCLASSES))
def test_a_subclass_compares_hashes_and_is_shown_by_its_fields(name: str) -> None:
    cause = SourceError("disk gone")
    error = _SUBCLASSES[name](cause)
    error.cause = cast("Any", None)
    other = _SUBCLASSES[name](SourceError("other"))
    other.cause = cast("Any", None)
    assert error.message != other.message
    assert error == other
    assert hash(error) == hash(other)
    assert "cause=None" in repr(error)
    assert "message" not in repr(error)
    error.cause = cause
    assert error == _SUBCLASSES[name](cause)
    assert error != other


@dataclass(eq=False)
class _WrapsInPostInit(ConfigError):
    def __post_init__(self) -> None:
        self.cause = SourceError(f"prod: {self.cause.message}")


class _WrapsInInit(ConfigError):
    def __init__(self, cause: SourceError | SchemaError) -> None:
        super().__init__(cause)
        self.cause = SourceError(f"prod: {cause.message}")


@pytest.mark.parametrize("cls", [_WrapsInPostInit, _WrapsInInit])
def test_a_subclass_whose_constructor_wraps_the_cause_shows_the_wrapped_one(
    cls: type[ConfigError],
) -> None:
    error = cls(SourceError("a"))
    assert error.message == str(error) == "SourceError: prod: a"
    assert list(vars(error)) == ["cause"]
    assert repr(error) == f"{cls.__qualname__}(cause={error.cause!r})"
    # A copy is made by the constructor, which wraps the cause again.
    for how in _COPIES.values():
        copied = how(error)
        assert copied.message == str(copied) == "SourceError: prod: prod: a"


class _OwnMessage(ConfigError):
    @property
    def message(self) -> str:
        return "mine"


class _FailingMessage(ConfigError):
    @property
    def message(self) -> str:
        raise AssertionError("read while the cause was replaced")


def test_replacing_the_cause_never_reads_a_subclass_s_own_message() -> None:
    error = _FailingMessage(SourceError("disk gone"))
    error.cause = cast("Any", None)
    assert error.cause is None
    own = _OwnMessage(SourceError("disk gone"))
    own.cause = cast("Any", None)
    assert own.message == "mine"


@pytest.mark.parametrize("how", sorted(_COPIES))
def test_a_subclass_with_its_own_message_keeps_it(how: str) -> None:
    copied = _COPIES[how](_OwnMessage(SourceError("disk gone")))
    assert copied.message == "mine"
    assert isinstance(copied.cause, SourceError)


def test_a_cause_set_past_setattr_still_gives_the_message() -> None:
    error = ConfigError.__new__(ConfigError)
    object.__setattr__(error, "cause", SourceError("disk gone"))
    assert error.message == "SourceError: disk gone"
    assert pickle.loads(pickle.dumps(error)).message == "SourceError: disk gone"


def test_a_frozen_subclass_is_refused_as_for_any_error_that_is_not_frozen() -> None:
    with pytest.raises(TypeError, match="cannot inherit frozen dataclass from a non-frozen one"):
        dataclass(frozen=True, eq=False)(type("Frozen", (ConfigError,), {}))


_PICKLED_BY_0_7_0 = (
    b"\x80\x04\x95\x9f\x00\x00\x00\x00\x00\x00\x00\x8c\rpyfect.errors\x94\x8c\x08_rebuild\x94"
    b"\x93\x94\x8c\rpyfect.config\x94\x8c\x0bConfigError\x94\x93\x94}\x94\x8c\x05cause\x94h\x02"
    b"\x8c\x16pyfect.config_provider\x94\x8c\x0bSourceError\x94\x93\x94}\x94(\x8c\x07message\x94"
    b"\x8c\tdisk gone\x94h\x07Nu\x86\x94R\x94}\x94bs\x86\x94R\x94}\x94b."
)
"""``pickle.dumps(ConfigError(SourceError("disk gone")), protocol=4)`` on pyfect 0.7.0."""


def test_an_error_pickled_by_0_7_0_still_loads_with_its_message() -> None:
    error: ConfigError = pickle.loads(_PICKLED_BY_0_7_0)
    assert error == ConfigError(SourceError("disk gone"))
    error.cause = cast("Any", None)
    assert error.message == "SourceError: disk gone"
