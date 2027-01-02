"""The helpers of Effect's ``encoding/Yaml.test.ts``: a document's value, a stream's, and the
message of the ``EncodingError`` text that cannot be read fails with."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pyfect.encoding import yaml
from pyfect.encoding.encoding_error import EncodingError
from pyfect.result import Err, Result


def parse(source: str) -> Any:
    return yaml.parse(source).get_or_raise()


def parse_all(source: str) -> list[Any]:
    return yaml.parse_all(source).get_or_raise()


def failure_message(
    source: str, decode: Callable[[str], Result[object, EncodingError]] = yaml.parse
) -> str:
    result = decode(source)
    assert isinstance(result, Err), result
    error = result.error
    assert (error.kind, error.module, error.input) == ("Decode", "Yaml", source)
    return error.message


def both_failure_messages(source: str) -> tuple[str, str]:
    """What ``parse`` and ``parse_all`` say about ``source``."""
    return failure_message(source), failure_message(source, yaml.parse_all)
