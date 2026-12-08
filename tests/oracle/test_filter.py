"""Ports of Effect's ``effect/test/Filter.test.ts``. Each test's docstring is the Effect test
title. pyfect's filter combinators are data-first, so the data-last title calls ``map``
with the filter first.

Every title is ported.
"""

from pyfect import filters
from pyfect.result import Err, Ok, Result


def _length(s: str) -> Result[int, str]:
    return Ok(len(s)) if s else Err("empty")


def test_maps_the_passing_value_data_first() -> None:
    """maps the passing value data-first"""
    assert filters.map(_length, lambda n: n * 2)("abc") == Ok(6)


def test_preserves_failures_without_calling_the_mapper_data_last() -> None:
    """preserves failures without calling the mapper data-last"""

    def mapper(_: int) -> int:
        raise AssertionError("mapper called on a failure")

    assert filters.map(_length, mapper)("") == Err("empty")
