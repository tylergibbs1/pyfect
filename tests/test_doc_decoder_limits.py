"""Each option in the streams guide's table of decoder limits is one its functions take.

The table listed ``max_element_size`` for ``xml.decode()``, which rejects it: it is an option
of ``xml.elements()``. Every row's functions must be calls (``xml.decode()``), so that each
row is checked. A name without a module is in the module named before it.
"""

import inspect
import re

import _source
import pytest

from pyfect import channel
from pyfect.encoding import csv, json_array, ndjson, schema_binary, sse, xml
from pyfect.rpc import serialization
from pyfect.stream import Stream

PAGE = _source.ROOT / "website" / "content" / "docs" / "streams.mdx"
HEADER = "| Decoder | Limit | Default |\n| --- | --- | --- |\n"
OWNERS: dict[str, object] = {
    "Stream": Stream,
    "channel": channel,
    "csv": csv,
    "json_array": json_array,
    "ndjson": ndjson,
    "schema_binary": schema_binary,
    "serialization": serialization,
    "sse": sse,
    "xml": xml,
}
FUNCTION = re.compile(r"`(?:(\w+)\.)?(\w+)\(\)`")
OPTION = re.compile(r"`(max_\w+)`")
# `split_lines_within(max_length)`: the function to use instead, and its option
REPLACEMENT = re.compile(r"`(\w+)\((max_\w+)\)`")


def _rows() -> list[str]:
    _, found, rest = PAGE.read_text().partition(HEADER)
    assert found, "the streams guide has no table of decoder limits"
    return rest.partition("\n\n")[0].splitlines()


def _options(row: str) -> list[tuple[str, str, str]]:
    """Each ``(owner, function, option)`` the row says exists."""
    _, functions, limits, _, _ = row.split("|")
    listed: list[tuple[str, str, str]] = []
    owner = ""
    for named_owner, function in FUNCTION.findall(functions):
        owner = named_owner or owner
        listed += [(owner, function, option) for option in OPTION.findall(limits)]
        listed += [(owner, instead, option) for instead, option in REPLACEMENT.findall(limits)]
    return listed


@pytest.mark.parametrize("row", _rows())
def test_each_listed_limit_is_an_option_of_its_functions(row: str) -> None:
    listed = _options(row)
    assert listed, f"no function call and option to check in: {row}"
    for owner, function, option in listed:
        parameters = inspect.signature(getattr(OWNERS[owner], function)).parameters
        assert option in parameters, f"{owner}.{function}() has no {option}"
