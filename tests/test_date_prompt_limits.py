"""``prompt.date`` at the first and last years a Python ``datetime`` holds (1 to 9999).

JavaScript's ``Date``, which Effect's prompt edits, goes on far beyond them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

import pyfect as fx
from pyfect import layer, path, testing
from pyfect.cli import prompt
from pyfect.file_system import layer_noop
from pyfect.testing import Services, TestTerminal, input_key, input_text

env = testing.layer_fixture(
    layer.merge(layer_noop(), path.layer, TestTerminal.layer()), scope="function"
)

FIRST = datetime(1, 1, 1)
LAST = datetime(9999, 12, 31, 23, 59, 59)


def _edited(initial: datetime, mask: str) -> fx.Effect[datetime, Any, Any]:
    return prompt.date("When", initial=initial, date_mask=mask).map(
        lambda result: result.replace(tzinfo=None)
    )


@testing.effect
def test_a_zero_typed_in_the_year_field_is_the_first_year(env: Services[Any]):
    yield from input_text("0\n")
    assert (yield from _edited(datetime(2024, 5, 6), "YYYY")) == datetime(1, 5, 6)


@testing.effect
def test_a_year_starting_with_a_zero_can_be_typed(env: Services[Any]):
    yield from input_text("0987\n")
    assert (yield from _edited(datetime(2024, 5, 6), "YYYY")) == datetime(987, 5, 6)


@pytest.mark.parametrize("mask", ["YYYY", "MM", "DD", "HH", "mm", "ss"])
@pytest.mark.parametrize(("key", "edge"), [("down", FIRST), ("up", LAST)], ids=["first", "last"])
@testing.effect
def test_an_arrow_past_the_edge_does_nothing(
    env: Services[Any], key: str, edge: datetime, mask: str
):
    yield from input_key(key)
    yield from input_key("enter")
    assert (yield from _edited(edge, mask)) == edge


@pytest.mark.parametrize("edge", [FIRST, LAST], ids=["first", "last"])
@testing.effect
def test_the_edges_are_submitted_as_aware_local_times(env: Services[Any], edge: datetime):
    yield from input_key("enter")
    result = yield from prompt.date("When", initial=edge)
    assert result.replace(tzinfo=None) == edge
    assert result.utcoffset() is not None
