"""Ports of Effect's ``encoding/Yaml.test.ts``: its ``document boundaries`` block, the
streams ``parseAll`` reads. Each test's docstring is the Effect test title; an ``it.each``
table is a parametrized test.

``parse_all`` returns a ``Result``, as Effect's does; ``parse`` raises ``ValueError`` until
pyfect 0.8.0. Both skip directives other than ``%YAML 1.2`` and a directive without a
following ``---`` until 0.8.0, so Effect's ``rejects %s`` table of directives is not ported
here (``tests/_effect_titles_080.py``), and neither is rejecting a plain scalar that continues
after a comment.
"""

from __future__ import annotations

import pytest

from pyfect.encoding import yaml
from pyfect.result import Err, Ok


def parse_all(source: str) -> list[object]:
    result = yaml.parse_all(source)
    assert isinstance(result, Ok), result
    return result.value


def parse_all_failure(source: str) -> str:
    result = yaml.parse_all(source)
    assert isinstance(result, Err), result
    assert result.error.kind == "Decode"
    assert result.error.module == "Yaml"
    assert result.error.input == source
    return result.error.message


def test_keeps_a_quoted_hash_and_continues_a_plain_scalar_after_a_document_start_marker():
    """keeps a quoted hash and continues a plain scalar after a document start marker"""
    source = "--- ['q # z', b\n  c]\n"
    assert yaml.parse(source) == ["q # z", "b c"]
    assert parse_all(source) == [["q # z", "b c"]]


def test_continues_a_plain_scalar_after_a_comment_on_a_document_start_line():
    """(pyfect) Effect 4.2 rejects a plain scalar continuing after a comment, also on a
    document start line; pyfect 0.7 folds it, as it does after any flow comment"""
    source = "--- ['a: \"q', b # end\n  c]\n"
    assert yaml.parse(source) == ['a: "q', "b c"]
    assert parse_all(source) == [['a: "q', "b c"]]


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("mappings", "a: 1\n---\nb: 2\n", [{"a": 1}, {"b": 2}]),
        ("sequences", "- one\n---\n- two\n", [["one"], ["two"]]),
        ("plain scalars", "one\n---\ntwo\n", ["one", "two"]),
        (
            "explicit initial marker",
            "---\na: 1\n--- # second document\nb: 2\n",
            [{"a": 1}, {"b": 2}],
        ),
        ("empty first document", "---\n---\nb: 2\n", [None, {"b": 2}]),
        ("empty trailing document", "a: 1\n---\n", [{"a": 1}, None]),
        ("end marker before a start marker", "a: 1\n...\n---\nb: 2\n", [{"a": 1}, {"b": 2}]),
        ("bare document after an end marker", "a: 1\n...\nb: 2\n", [{"a": 1}, {"b": 2}]),
        (
            "content on start marker lines",
            "--- a\n--- [1, 2]\n--- &x {b: 1}\n",
            ["a", [1, 2], {"b": 1}],
        ),
        (
            "start marker content after a mapping",
            'a: 1\n--- {b: 2}\n--- "x: y"\n',
            [{"a": 1}, {"b": 2}, "x: y"],
        ),
        ("an anchored empty document", "--- &a\n--- b\n", [None, "b"]),
        (
            "quoted hashes on start marker lines",
            '--- "a # b"\n--- \'a # b\'\n--- ["a # b"]\n',
            ["a # b", "a # b", ["a # b"]],
        ),
        (
            "separation whitespace after markers and directives",
            "a: 1\n... \t\n%YAML\t1.2 \n---\nb: 2\n",
            [{"a": 1}, {"b": 2}],
        ),
        (
            "byte order marks in document prefixes",
            "1\n...\n﻿---\n2\n...\n﻿%YAML 1.2\n---\n3\n",
            [1, 2, 3],
        ),
    ],
)
def test_parses_a_stream_with_parse_all_and_rejects_it_in_parse(
    name: str, source: str, expected: list[object]
):
    """parses a stream of %s with parseAll and rejects it in parse"""
    assert parse_all(source) == expected, name
    with pytest.raises(ValueError, match="parse_all"):
        yaml.parse(source)


@pytest.mark.parametrize(
    ("name", "source"), [("empty input", ""), ("comment-only input", "# comment\n\n")]
)
def test_parses_as_an_empty_stream(name: str, source: str):
    """parses %s as an empty stream"""
    assert parse_all(source) == [], name


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        (
            "2.7",
            (
                "# Ranking of 1998 home runs\n---\n- Mark McGwire\n- Sammy Sosa\n- Ken Griffey\n\n"
                "# Team ranking\n---\n- Chicago Cubs\n- St Louis Cardinals\n"
            ),
            [["Mark McGwire", "Sammy Sosa", "Ken Griffey"], ["Chicago Cubs", "St Louis Cardinals"]],
        ),
        (
            "2.8",
            (
                "---\ntime: 20:03:20\nplayer: Sammy Sosa\naction: strike (miss)\n...\n---\n"
                "time: 20:03:47\nplayer: Sammy Sosa\naction: grand slam\n...\n"
            ),
            [
                {"time": "20:03:20", "player": "Sammy Sosa", "action": "strike (miss)"},
                {"time": "20:03:47", "player": "Sammy Sosa", "action": "grand slam"},
            ],
        ),
        ("9.2", "%YAML 1.2\n---\nDocument\n... # Suffix\n", ["Document"]),
        (
            "9.3",
            "Bare\ndocument\n...\n# No document\n...\n|\n%!PS-Adobe-2.0 # Not the first line\n",
            ["Bare document", "%!PS-Adobe-2.0 # Not the first line\n"],
        ),
        ("9.4", "---\n{ matches\n% : 20 }\n...\n---\n# Empty\n...\n", [{"matches %": 20}, None]),
        (
            "9.5",
            "%YAML 1.2\n--- |\n%!PS-Adobe-2.0\n...\n%YAML 1.2\n---\n# Empty\n...\n",
            ["%!PS-Adobe-2.0\n", None],
        ),
        (
            "9.6",
            "Document\n---\n# Empty\n...\n%YAML 1.2\n---\nmatches %: 20\n",
            ["Document", None, {"matches %": 20}],
        ),
    ],
)
def test_parses_yaml_1_2_2_example_with_parse_all(name: str, source: str, expected: list[object]):
    """parses YAML 1.2.2 example %s with parseAll"""
    assert parse_all(source) == expected, name


def test_scopes_anchors_to_their_document():
    """scopes anchors to their document"""
    assert parse_all("a: &x 1\nb: *x\n---\nc: &x 2\nd: *x\n") == [
        {"a": 1, "b": 1},
        {"c": 2, "d": 2},
    ]
    assert "alias" in parse_all_failure("a: &x 1\n---\nb: *x\n")


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("content after an end marker following a mapping", "a: 1\n... trailing: 2\n"),
        ("a block mapping on a start marker line", "--- a: 1\n"),
        ("a block sequence on a start marker line", "--- - 1\n"),
    ],
)
def test_rejects_content_a_document_marker_line_cannot_hold(name: str, source: str):
    """(pyfect) pyfect 0.7 read these markers as text (``{"--- a": 1}``); content after
    ``...`` and a block collection after ``---`` fail, as in Effect"""
    with pytest.raises(ValueError):
        yaml.parse(source)
    parse_all_failure(source)


def test_ends_a_document_s_block_scalar_at_a_marker_with_its_line_break():
    """(pyfect) a marker ends the document's text after a line break, which clip keeps"""
    assert parse_all("--- |\n  a\n--- >+\n  b\n\n...\n") == ["a\n", "b\n\n"]


def test_returns_nesting_past_the_recursion_limit_as_a_failure():
    """(pyfect) ``parse_all`` returns the failure ``parse`` raises for deep nesting"""
    assert "nested too deeply" in parse_all_failure("[" * 100_000 + "]" * 100_000)


@pytest.mark.parametrize(
    ("source", "expected"),
    [("|\n--- x\n", ["", "x"]), ('"a\n--- b"\n', None), ("a\n...\nb\n", ["a", "b"])],
)
def test_ends_a_root_scalar_at_a_document_marker(source: str, expected: list[object] | None):
    """(pyfect) pyfect 0.7 read a ``---`` or ``...`` line inside a root block or quoted
    scalar as its content; a marker at the start of a line always ends the document"""
    with pytest.raises(ValueError, match="parse_all"):
        yaml.parse(source)
    if expected is None:
        parse_all_failure(source)
    else:
        assert parse_all(source) == expected
