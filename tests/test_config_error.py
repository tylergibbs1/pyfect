"""``ConfigError.message`` is fixed when the error is made (Effect #10939): whatever later
happens to ``cause``, every way of showing or copying the error still says what went wrong."""

from __future__ import annotations

import copy
import logging
import pickle
import traceback
from collections.abc import Callable
from dataclasses import fields, replace
from typing import Any, cast

import pytest

from pyfect.config import ConfigError, Pointer, SchemaError
from pyfect.config_provider import SourceError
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


def test_a_new_cause_is_shown_after_the_message_it_was_made_with() -> None:
    error = _error()
    error.cause = SourceError("disk gone")
    assert error.message == _MISSING
    assert str(error) == f"{_MISSING}: SourceError: disk gone"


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


def test_the_message_is_neither_a_field_nor_an_attribute_that_is_listed() -> None:
    error = _error()
    assert [f.name for f in fields(error)] == ["cause"]
    assert list(vars(error)) == ["cause"]
    assert repr(error) == f"ConfigError(cause={error.cause!r})"
