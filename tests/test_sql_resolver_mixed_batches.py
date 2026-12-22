"""A SQL batch in which some requests fail to encode: those keep their ``SchemaError`` and the
others get their results (Effect-TS/effect#11595, whose new ``SqlResolver.test.ts`` titles the
docstrings name)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.sql import resolver as R

_Positive = S.Number.check(S.is_greater_than(0))


def _key(request: float) -> float:
    # A key function may count on a valid payload, as the test's ``date.toISOString()`` does.
    if request < 0:
        raise ValueError("Invalid time value")
    return request


_RESOLVERS: dict[str, tuple[Callable[[], R.SqlResolver[float, Any, Any, Any]], object]] = {
    "ordered": (
        lambda: R.ordered(request=_Positive, result=S.Number, execute=fx.succeed),
        2,
    ),
    "grouped": (
        lambda: R.grouped(
            request=_Positive,
            request_group_key=_key,
            result=S.Number,
            result_group_key=lambda result, _row: result,
            execute=fx.succeed,
        ),
        (2,),
    ),
    "find_by_id": (
        lambda: R.find_by_id(
            id=_Positive,
            result=S.Number,
            result_id=lambda result, _row: result,
            execute=fx.succeed,
        ),
        2,
    ),
    "void": (lambda: R.void(request=_Positive, execute=fx.succeed), None),
}


@pytest.mark.parametrize(("make", "expected"), _RESOLVERS.values(), ids=_RESOLVERS.keys())
@testing.effect
def test_completes_valid_requests_when_another_request_fails_encoding(
    make: Callable[[], R.SqlResolver[float, Any, Any, Any]], expected: object
):
    """grouped / completes valid requests when another grouped request fails encoding"""
    execute = R.request(make())

    invalid, valid = yield from fx.all(
        execute(-1).flip(), execute(2).exit(), concurrency="unbounded"
    )

    assert isinstance(invalid, S.SchemaError)
    assert valid == fx.Success(expected)


@pytest.mark.parametrize("make", [make for make, _ in _RESOLVERS.values()], ids=_RESOLVERS.keys())
@testing.effect
def test_caches_the_schema_error_of_a_request_that_fails_encoding_in_a_mixed_batch(
    make: Callable[[], R.SqlResolver[float, Any, Any, Any]],
):
    """void / caches the schema error of a request that fails encoding in a mixed batch;
    findById / caches the schema error of an id that fails encoding in a mixed batch"""
    execute = R.request((yield from make().with_cache(capacity=10)))

    yield from fx.all(execute(-1).exit(), execute(2), concurrency="unbounded")
    # Let the batch finish completing its remaining entries.
    yield from fx.yield_now()

    assert isinstance((yield from execute(-1).flip()), S.SchemaError)
