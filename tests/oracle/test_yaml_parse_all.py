"""Ports of Effect's ``encoding/Yaml.test.ts``: its ``document boundaries`` block, the
streams ``parseAll`` reads. Each test's docstring is the Effect test title; an ``it.each``
table is a parametrized test."""

from __future__ import annotations

import pytest

from pyfect.encoding import yaml
from pyfect.result import Ok

from ._yaml import both_failure_messages, failure_message, parse, parse_all


def test_keeps_a_quoted_hash_and_continues_a_plain_scalar_after_a_document_start_marker():
    """keeps a quoted hash and continues a plain scalar after a document start marker"""
    source = "--- ['q # z', b\n  c]\n"
    assert parse(source) == ["q # z", "b c"]
    assert parse_all(source) == [["q # z", "b c"]]


def test_rejects_a_plain_scalar_continuing_after_a_comment_on_a_document_start_line():
    """rejects a plain scalar continuing after a comment on a document start line"""
    both_failure_messages("--- ['a: \"q', b # end\n  c]\n")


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
    assert "parse_all" in failure_message(source)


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
    assert "alias" in failure_message("a: &x 1\n---\nb: *x\n", yaml.parse_all)


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a directive without a start marker", "%YAML 1.2\na: 1\n"),
        ("a directive after a bare document", "a: 1\n%YAML 1.2\n---\nb: 2\n"),
        ("an unsupported YAML version", "%YAML 1.1\n---\na: yes\n"),
        ("a YAML directive with extra parameters", "%YAML 1.2 x\n---\na\n"),
        ("a TAG directive", "%TAG !e! tag:example.com,2000:\n---\na: 1\n"),
        ("an indented plain scalar starting with %", "a:\n  %foo\nb: 1\n"),
        ("content after an end marker following a mapping", "a: 1\n... trailing: 2\n"),
        ("a non-separation character after an end marker", "a: 1\n... \u00a0\n"),
        ("a non-separation character before an end marker comment", "a: 1\n... \u00a0 # tail\n"),
        (
            "an unsupported YAML version after a byte order mark",
            "1\n...\n\ufeff%YAML 1.1\n---\na: yes\n",
        ),
    ],
)
def test_document_boundaries_rejects(name: str, source: str):
    """document boundaries rejects %s"""
    both_failure_messages(source)


@pytest.mark.parametrize("source", ["--- a: 1\n", "--- - 1\n"])
def test_rejects_a_block_collection_on_a_document_start_line(source: str):
    """(pyfect) it starts on the line after the marker"""
    for message in both_failure_messages(source):
        assert message == "Block collections cannot start on the document start line at line 1"


def test_ends_a_document_s_block_scalar_at_a_marker_with_its_line_break():
    """(pyfect) a marker ends the document's text after a line break, which clip keeps"""
    assert parse_all("--- |\n  a\n--- >+\n  b\n\n...\n") == ["a\n", "b\n\n"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [("|\n--- x\n", ["", "x"]), ("a\n...\nb\n", ["a", "b"])],
)
def test_ends_a_root_scalar_at_a_document_marker(source: str, expected: list[object]):
    """(pyfect) a marker at the start of a line always ends the document"""
    assert "parse_all" in failure_message(source)
    assert parse_all(source) == expected


def test_a_quoted_scalar_does_not_continue_past_a_document_marker():
    """(pyfect) a ``---`` line inside quotes ends the document, so the scalar is not closed"""
    for message in both_failure_messages('"a\n--- b"\n'):
        assert message == "Unterminated quoted YAML scalar"


def test_strips_a_run_of_byte_order_marks_at_once():
    """(pyfect) each mark may start a document prefix, and a run of them costs one pass"""
    assert parse_all("\ufeff" * 200_000 + "a: 1\n") == [{"a": 1}]
    assert yaml.parse("\ufeff") == Ok(None)
