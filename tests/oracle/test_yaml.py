"""Ports of Effect's ``encoding/Yaml.test.ts``. Each test's docstring is the
Effect test title; an ``it.each`` table is a parametrized test."""

from __future__ import annotations

import re
from collections.abc import Callable

import pytest

from pyfect.encoding import yaml
from pyfect.result import Ok

from ._yaml import both_failure_messages, failure_message, parse, parse_all


def test_parses_nested_block_and_flow_collections():
    """parses nested block and flow collections"""
    source = """
name: effect
enabled: true
ports: [3000, 3001]
database:
  host: localhost
  credentials:
    - user: root
      roles: [admin, writer]
    - user: guest
      roles: []
"""
    assert parse(source) == {
        "name": "effect",
        "enabled": True,
        "ports": [3000, 3001],
        "database": {
            "host": "localhost",
            "credentials": [
                {"user": "root", "roles": ["admin", "writer"]},
                {"user": "guest", "roles": []},
            ],
        },
    }


def test_parses_quoted_and_block_scalars():
    """parses quoted and block scalars"""
    source = """
quoted: "line\\nvalue"
literal: |
  first
  second
folded: >-
  first
  second
"""
    assert parse(source) == {
        "quoted": "line\nvalue",
        "literal": "first\nsecond\n",
        "folded": "first second",
    }


def test_preserves_paragraph_and_indentation_breaks_in_folded_block_scalars():
    """preserves paragraph and indentation breaks in folded block scalars"""
    source = """
paragraph: >-
  first

  second
indented: >-
  first
    second
  third
"""
    assert parse(source) == {
        "paragraph": "first\nsecond",
        "indented": "first\n  second\nthird",
    }


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        (
            "leading blanks before a more-indented first line",
            "message: >-2\n\n    first\n  second\n",
            "\n  first\nsecond",
        ),
        (
            "keep chomping after a more-indented final line",
            "message: >+2\n  first\n    second\n",
            "first\n  second\n",
        ),
        (
            "multiple blank paragraph lines",
            "message: >-\n  first\n\n\n  second\n",
            "first\n\nsecond",
        ),
        ("literal tab content", "message: |\n  all:\n  \tcc\n", "all:\n\tcc\n"),
        ("folded tab-led content", "message: >\n  a\n  \tb\n  c\n", "a\n\tb\nc\n"),
        ("whitespace-only content", "message: |\n  a\n    \n  b\n", "a\n  \nb\n"),
        ("explicit-indicator leading whitespace", "message: |1\n   \n  x\n", "  \n x\n"),
    ],
)
def test_preserves(name: str, source: str, expected: str):
    """preserves %s"""
    assert parse(source) == {"message": expected}, name


_SIBLING_CHOMPING = [
    ("strip", "-", "  text\n\n\n", "text"),
    ("clip", "", "  text\n\n\n", "text\n"),
    ("keep", "+", "  text\n\n\n", "text\n\n\n"),
    ("keep without trailing empty lines", "+", "  text\n", "text\n"),
    ("empty clip", "", "", ""),
    ("empty keep", "+", "", ""),
    ("keep with only empty lines", "+", "\n\n", "\n\n"),
]


@pytest.mark.parametrize("style", ["|", ">"])
@pytest.mark.parametrize(("name", "chomp", "content", "expected"), _SIBLING_CHOMPING)
def test_block_scalar_chomping_applies_before_a_sibling_key(
    style: str, name: str, chomp: str, content: str, expected: str
):
    """block scalar chomping (%s) applies %s before a sibling key"""
    assert parse(f"message: {style}{chomp}\n{content}next: 1\n") == {
        "message": expected,
        "next": 1,
    }, name


@pytest.mark.parametrize("style", ["|", ">"])
@pytest.mark.parametrize(
    ("name", "chomp", "content", "expected"),
    [
        ("clip without a final line break", "", "  text", "text"),
        ("keep without a final line break", "+", "  text", "text"),
        ("keep with trailing empty lines", "+", "  text\n\n\n", "text\n\n\n"),
    ],
)
def test_block_scalar_chomping_applies_at_end_of_input(
    style: str, name: str, chomp: str, content: str, expected: str
):
    """block scalar chomping (%s) applies %s at end-of-input"""
    assert parse(f"message: {style}{chomp}\n{content}") == {"message": expected}, name


def test_parses_yaml_1_2_2_example_8_6_empty_scalar_chomping():
    """parses YAML 1.2.2 example 8.6 (empty scalar chomping)"""
    assert parse("strip: >-\n\nclip: >\n\nkeep: |+\n\n") == {
        "strip": "",
        "clip": "",
        "keep": "\n",
    }


def test_preserves_kept_trailing_lines_in_block_sequence_entries():
    """preserves kept trailing lines in block sequence entries"""
    assert parse("- |+\n  first\n\n- second\n") == ["first\n\n", "second"]


@pytest.mark.parametrize(
    ("indicator", "content", "expected"),
    [
        ("|", "    first\n    second\n", "first\nsecond\n"),
        (">-", "\n    first\n    second\n\n", "\nfirst second"),
        ("|2+", "    # text\n\n", "  # text\n\n"),
    ],
)
def test_ends_scalars_before_less_indented_comments(indicator: str, content: str, expected: str):
    """ends %s scalars before less-indented comments"""
    assert parse(f"message: {indicator}\n{content} # outside\nnext: 1\n") == {
        "message": expected,
        "next": 1,
    }


def test_rejects_less_indented_block_scalar_content():
    """rejects less-indented block scalar content"""
    failure_message("message: |\n    first\n  second\nnext: 1\n")


def test_resolves_aliases():
    """resolves aliases"""
    source = """
defaults: &defaults
  host: localhost
  port: 5432
development:
  settings: *defaults
"""
    assert parse(source) == {
        "defaults": {"host": "localhost", "port": 5432},
        "development": {"settings": {"host": "localhost", "port": 5432}},
    }


def test_rejects_invalid_indentation():
    """rejects invalid indentation"""
    failure_message("root:\n   child: true\n  sibling: false\n")


def test_rejects_block_keys_with_content_after_their_closing_quote():
    """rejects block keys with content after their closing quote"""
    for source in (
        '"a" "b": 1\n',
        "'a' x 'b': 1\n",
        '"a"b: 1\n',
        '!!str "a" x: 1\n',
        'x:\n  - "a" b: 1\n',
    ):
        both_failure_messages(source)
    assert parse("\"a\" : 1\n'b''c' : 2\n") == {"a": 1, "b'c": 2}


def test_allows_tabs_on_comment_and_blank_lines_outside_scalars():
    """allows tabs on comment and blank lines outside scalars"""
    assert parse("a: 1\n\t# comment\n\t\nb: 2\n") == {"a": 1, "b": 2}


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("structural indentation", "root:\n\tchild: true\n"),
        ("below block content indentation", "text: |\n  x\n\t\nnext: 1\n"),
        ("plain continuation", "text: a\n\t\n  b\n"),
        ("single-quoted continuation", "text: 'a\n\tb'\n"),
        ("double-quoted continuation", 'text: "a\n\tb"\n'),
    ],
)
def test_rejects_tabs_in(name: str, source: str):
    """rejects tabs in %s"""
    assert "Tabs cannot be used for YAML indentation" in failure_message(source)


def test_rejects_leading_empty_lines_more_indented_than_the_first_block_content_line():
    """rejects leading empty lines more indented than the first block content line"""
    failure_message("text: |\n    \n  \tx\n")


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        (
            "top-level mapping value",
            "allowed-tools:\n- Read\n- Bash\n",
            {"allowed-tools": ["Read", "Bash"]},
        ),
        (
            "nested mapping value",
            "metadata:\n  tools:\n  - Read\n",
            {"metadata": {"tools": ["Read"]}},
        ),
        (
            "multiple sequences and sibling keys",
            "tools:\n- Read\n- Bash\nroles:\n- admin\nenabled: true\n",
            {"tools": ["Read", "Bash"], "roles": ["admin"], "enabled": True},
        ),
        (
            "comments and blank lines before and between items",
            (
                "tools: # key comment\n# before sequence\n\n- Read # item comment\n"
                "  # between items\n\n- Bash\n"
            ),
            {"tools": ["Read", "Bash"]},
        ),
        (
            "nested mapping items and their indentless sequences",
            (
                "steps:\n- name: deploy\n  tools:\n  - Read\n  - Bash\n  enabled: true\n"
                "- name: verify\n"
            ),
            {
                "steps": [
                    {"name": "deploy", "tools": ["Read", "Bash"], "enabled": True},
                    {"name": "verify"},
                ]
            },
        ),
        (
            "nested sequences ending at mapping boundaries",
            "metadata:\n  tools:\n  - Read\n  roles:\n  - admin\n  enabled: true\nname: deploy\n",
            {
                "metadata": {"tools": ["Read"], "roles": ["admin"], "enabled": True},
                "name": "deploy",
            },
        ),
        (
            "multiline descriptions alongside sequences",
            (
                "description: Deploy the service\n  and verify it.\ntools:\n- Read\nmetadata:\n"
                "  description: 'Check\n    the logs'\n  tools:\n  - Bash\n"
            ),
            {
                "description": "Deploy the service and verify it.",
                "tools": ["Read"],
                "metadata": {"description": "Check the logs", "tools": ["Bash"]},
            },
        ),
    ],
)
def test_indentless_sequences_parses(name: str, source: str, expected: object):
    """indentless sequences parses $name"""
    assert parse(source) == expected, name


_FLOW_SCALARS = [
    (
        "plain scalar starting below the key",
        "description:\n  Deploy the service\n  and verify it.\n",
        "Deploy the service and verify it.",
    ),
    (
        "plain scalar starting on the key line",
        "description: Deploy the service\n  and verify it.\n",
        "Deploy the service and verify it.",
    ),
    (
        "varying continuation indentation",
        "description:\n    Deploy\n  the service\n      and verify it.\n",
        "Deploy the service and verify it.",
    ),
    ("one blank line", "description: Deploy\n\n  and verify.\n", "Deploy\nand verify."),
    ("multiple blank lines", "description: Deploy\n\n\n  and verify.\n", "Deploy\n\nand verify."),
    (
        "whitespace-only blank line",
        "description: Deploy\n   \n  and verify.\n",
        "Deploy\nand verify.",
    ),
    (
        "leading and trailing comments",
        (
            "# before key\ndescription: # before value\n  # before scalar\n  Deploy\n"
            "  and verify. # after scalar\n# after value\n"
        ),
        "Deploy and verify.",
    ),
    ("trailing whitespace", "description: Deploy  \n    and verify.  \n", "Deploy and verify."),
    ("CRLF line breaks", "description: Deploy\r\n  and verify.\r\n", "Deploy and verify."),
    ("double-quoted scalar", 'description: "Deploy it\n  and more"\n', "Deploy it and more"),
    ("single-quoted scalar", "description: 'Deploy it\n  and more'\n", "Deploy it and more"),
    (
        "single-quoted apostrophe",
        "description: 'Deploy it\n  and don''t stop'\n",
        "Deploy it and don't stop",
    ),
    (
        "double-quoted blank lines",
        'description: "Deploy\n\n\n  and verify."\n',
        "Deploy\n\nand verify.",
    ),
    ("single-quoted blank line", "description: 'Deploy\n\n  and verify.'\n", "Deploy\nand verify."),
    (
        "quoted whitespace folding",
        'description: "Deploy  \n    and verify."\n',
        "Deploy and verify.",
    ),
    ("double-quoted escaped line break", 'description: "De\\\n  ploy"\n', "Deploy"),
    ("space before escaped line break", 'description: "Deploy \\\n  it"\n', "Deploy it"),
    ("escaped line break followed by blank line", 'description: "Deploy\\\n\n  it"\n', "Deploy it"),
    (
        "space before escaped line break followed by blank line",
        'description: "Deploy \\\n\n  it"\n',
        "Deploy  it",
    ),
    ("escaped leading space after line break", 'description: "Deploy\\\n  \\ it"\n', "Deploy it"),
    (
        "escaped trailing space before a folded break",
        'description: "Deploy\\ \n  it"\n',
        "Deploy  it",
    ),
    (
        "escaped literal tab before a folded break",
        'description: "Deploy\\\t\n  it"\n',
        "Deploy\t it",
    ),
    (
        "escaped break followed by multiple blank lines",
        'description: "Deploy\\\n\n\n  it"\n',
        "Deploy\nit",
    ),
    (
        "hash inside double quotes",
        'description: "Deploy\n  # still text" # comment\n',
        "Deploy # still text",
    ),
    (
        "hash inside single quotes",
        "description: 'Deploy\n  # still text' # comment\n",
        "Deploy # still text",
    ),
    (
        "colon and hash without separating spaces",
        "description: Visit https://example.com\n  for issue#123\n",
        "Visit https://example.com for issue#123",
    ),
    (
        "apostrophe in plain text before a comment",
        "description: Don't deploy # comment\n",
        "Don't deploy",
    ),
    (
        "quote in plain text before a comment",
        'description: Use a "quote # comment\n',
        'Use a "quote',
    ),
    (
        "single quote starting a plain continuation",
        "description: Deploy\n  'it # end\n",
        "Deploy 'it",
    ),
    (
        "double quote starting a plain continuation",
        'description: Deploy\n  "it # end\n',
        'Deploy "it',
    ),
    (
        "bracket and quote inside plain text",
        "description: plain [ a 'quote # comment\n",
        "plain [ a 'quote",
    ),
]


@pytest.mark.parametrize(("name", "source", "expected"), _FLOW_SCALARS)
def test_multiline_flow_scalars_folds(name: str, source: str, expected: str):
    """multiline flow scalars folds %s"""
    assert parse(source) == {"description": expected}, name
    nested = "\n".join(f"  {line}" for line in re.split(r"\r?\n", source))
    assert parse(f"metadata:\n{nested}") == {"metadata": {"description": expected}}, name


def test_ends_plain_scalars_at_sibling_keys_after_terminating_comments():
    """ends plain scalars at sibling keys after terminating comments"""
    source = "description: Deploy\n  and verify. # end\n# between keys\nenabled: true\n"
    assert parse(source) == {"description": "Deploy and verify.", "enabled": True}


def test_folds_plain_sequence_items():
    """folds plain sequence items"""
    assert parse("- Deploy\n  and verify.\n- Finish\n") == ["Deploy and verify.", "Finish"]


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        (
            "JSON-style mapping below its key",
            'example:\n  {\n    "active_anon": 1572864,\n    "active_file": 5115904\n  }\n',
            {"example": {"active_anon": 1572864, "active_file": 5115904}},
        ),
        ("closing bracket at the parent indentation", "a: [\n  1,\n  2\n]\n", {"a": [1, 2]}),
        (
            "nested collections",
            "a: {\n  b: [\n    1\n  ],\n  c: {d: 2}\n  }\n",
            {"a": {"b": [1], "c": {"d": 2}}},
        ),
        ("sibling key after the collection", "a: [\n  1\n  ]\nb: 2\n", {"a": [1], "b": 2}),
        ("comment and blank lines", "a: [1, # one\n# between\n\n  2]\n", {"a": [1, 2]}),
        (
            "quoted hash after a comma on a continuation line",
            'a: [\n  1, "a # b"\n  ]\n',
            {"a": [1, "a # b"]},
        ),
        ("multiline plain values", "a: [b\n  c, d\n\n  e]\n", {"a": ["b c", "d\ne"]}),
        (
            "multiline quoted items",
            "a: [\"x\n  y\", 'p\n\n  q']\nb: 1\n",
            {"a": ["x y", "p\nq"], "b": 1},
        ),
        (
            "multiline quoted keys and values",
            "a: {k: \"v\n  w\", 'k2\n  x': 1}\n",
            {"a": {"k": "v w", "k2 x": 1}},
        ),
        ("escaped line break in a quoted item", 'a: ["x\\\n  y"]\n', {"a": ["xy"]}),
        (
            "escaped trailing space before a quoted line break",
            'a: ["x\\ \n  y"]\n',
            {"a": ["x  y"]},
        ),
        (
            "escaped literal tab before a quoted line break",
            'a: ["x\\\t\n  y"]\n',
            {"a": ["x\t y"]},
        ),
        ("hash on a quoted continuation line", 'a: ["x\n  # y"]\n', {"a": ["x # y"]}),
        ("escaped single quote across lines", "a: ['it''s\n  ok']\n", {"a": ["it's ok"]}),
        ("white space around a quoted line break", 'a: ["x  \n  \ty"]\n', {"a": ["x y"]}),
        (
            "quoted continuation at the collection's indentation",
            'a:\n  ["x\n  y"]\n',
            {"a": ["x y"]},
        ),
        ("single quote starting a plain continuation", "a: [b\n  'c # end\n  ]\n", {"a": ["b 'c"]}),
        (
            "double quote starting a plain continuation",
            'a: [b\n  "c # end\n  ]\n',
            {"a": ['b "c']},
        ),
        ("comma on the line after a comment", "a: [b # end\n  , c]\n", {"a": ["b", "c"]}),
        ("quoted item on the line after a comma", "a: [b,\n  'c # d']\n", {"a": ["b", "c # d"]}),
        ("quoted value on the line after its key", "a: {k:\n  'v # x'}\n", {"a": {"k": "v # x"}}),
    ],
)
def test_multiline_flow_collections_parses(name: str, source: str, expected: object):
    """multiline flow collections parses %s"""
    assert parse(source) == expected, name


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("continuation at the parent indentation", "a: {\nb: 1 }\n"),
        ("unterminated collection before a sibling key", "a: [1,\n  2\nb: 3\n"),
        ("content after the closing bracket", "a: [1,\n  2] extra\n"),
        ("quoted continuation at the parent indentation", 'a: ["x\ny"]\n'),
        ("unterminated multiline quoted item", 'a: ["x\n  y]\n'),
        ("quoted hash at the parent indentation", 'a: ["x\n# y"]\n'),
        ("quoted bracket at the parent indentation", 'a: ["x\n]y"]\n'),
        ("continuation after an inline comment", "a: [b # end\n  c]\n"),
        ("continuation after a comment line", "a: [b\n  # end\n  c]\n"),
        ("key continuation after an inline comment", "a: {b # end\n  c: 1}\n"),
    ],
)
def test_multiline_flow_collections_rejects(name: str, source: str):
    """multiline flow collections rejects %s"""
    failure_message(source)


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("colon followed by space", "description: Use when: deploy\n"),
        ("colon at end of plain scalar", "description: Deploy:\n"),
        ("colon followed by tab", "description: Use when:\tdeploy\n"),
        ("colon in a continuation", "description: Deploy\n  when: ready\n"),
        ("continuation after an inline comment", "description: Deploy # end\n  and verify.\n"),
        ("continuation after a comment line", "description: Deploy\n  # end\n  and verify.\n"),
        (
            "continuation after a trailing continuation comment",
            "description: Deploy\n  and verify # end\n  again\n",
        ),
        (
            "continuation after a comment following a literal single quote",
            "description: Deploy\n  'it # end\n  again\n",
        ),
        (
            "continuation after a comment following a literal double quote",
            'description: Deploy\n  "it # end\n  again\n',
        ),
        ("unterminated double quote", 'description: "Deploy\n  and verify\n'),
        ("unterminated single quote", "description: 'Deploy\n  and verify\n"),
        ("content after closing double quote", 'description: "Deploy\n  it" extra\n'),
        ("content after closing single quote", "description: 'Deploy\n  it' extra\n"),
        ("tab-indented scalar", "description:\n\tDeploy\n"),
        ("duplicate key", "description: first\ndescription: second\n"),
    ],
)
def test_scalar_conformance_boundaries_rejects(name: str, source: str):
    """scalar conformance boundaries rejects %s"""
    failure_message(source)


def test_preserves_numeric_decoding_and_quoted_colon_content():
    """preserves numeric decoding and quoted colon content"""
    source = "description: 123\nquoted: 'Use when: deploy'\ntrailing: \"Deploy:\"\n"
    assert parse(source) == {
        "description": 123,
        "quoted": "Use when: deploy",
        "trailing": "Deploy:",
    }


def test_resolves_plain_scalars_with_the_core_schema():
    """resolves plain scalars with the core schema"""
    source = (
        "a: tRuE\nb: nULL\nc: .iNf\nd: 0X1F\ne: 0O17\nf: 1_000\ng: _1\nh: 012\ni: -012\n"
        "j: 5.\nk: .5e3\nl: 0.\n"
    )
    assert parse(source) == {
        "a": "tRuE",
        "b": "nULL",
        "c": ".iNf",
        "d": "0X1F",
        "e": "0O17",
        "f": "1_000",
        "g": "_1",
        "h": 12,
        "i": -12,
        "j": 5,
        "k": 500,
        "l": 0,
    }


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("null", None),
        ("Null", None),
        ("NULL", None),
        ("~", None),
        ("True", True),
        ("FALSE", False),
        ("-0x10", "-0x10"),
        ("+0o7", "+0o7"),
        ("+12", 12),
        ("-.INF", float("-inf")),
        ("+.inf", float("inf")),
        ("+.nan", "+.nan"),
        ("1.", 1.0),
        ("1e3", 1000.0),
        ("1e", "1e"),
        ("2024-01-01", "2024-01-01"),
        ("yes", "yes"),
    ],
)
def test_reads_an_integer_as_an_int_and_another_number_as_a_float(source: str, expected: object):
    """(pyfect) the core schema's spellings, in Python's types"""
    value = parse(source)
    assert value == expected
    assert type(value) is type(expected)


_SHAPES = [
    ("indentless sequence", "tools:\n- Read\n- Bash\n"),
    ("nested indentless sequence", "metadata:\n  tools:\n  - Read\n"),
    ("multiline plain scalar", "description: Deploy\n  and verify.\n"),
    ("multiline quoted scalar", 'description: "Deploy\n  and verify."\n'),
]


@pytest.mark.parametrize(
    ("name", "malformed"),
    [
        ("unterminated flow sequence", "broken: [one, two\n"),
        ("unterminated flow mapping", "broken: {one: two\n"),
        ("unmatched top-level line", "broken: true\nunmatched\n"),
        ("tab indentation", "broken:\n\tchild: true\n"),
        ("invalid mapping indentation", "broken:\n   child: true\n  sibling: false\n"),
        ("duplicate keys", "broken: one\nbroken: two\n"),
    ],
)
def test_rejects_alone_and_before_or_after_valid_shapes(name: str, malformed: str):
    """malformed content around compatibility shapes rejects %s alone and before or
    after valid shapes"""
    failure_message(malformed)
    for shape, source in _SHAPES:
        failure_message(malformed + source)
        failure_message(source + malformed)
        assert shape, name


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("an indentless mapping value", "a:\n- - 1\n  - 2\n", {"a": [[1, 2]]}),
        ("an indented mapping value", "a:\n  - - 1\n    - 2\n", {"a": [[1, 2]]}),
        ("a root sequence", "- - 1\n  - 2\n", [[1, 2]]),
        ("a blank line between nested entries", "- - 1\n\n  - 2\n", [[1, 2]]),
        ("a nested entry after a scalar item", "a:\n- 1\n- - 2\n", {"a": [1, [2]]}),
        ("a nested mapping item", "a:\n- - b: 1\n", {"a": [[{"b": 1}]]}),
        ("a single-line nested sequence", "- - 1\n", [[1]]),
        ("an empty nested entry", "- -\n", [[None]]),
        ("three levels", "- - - 1\n    - 2\n  - 3\n- 4\n", [[[1, 2], 3], 4]),
        (
            "extra space after the outer dash",
            "-   - 1\n    - b: 1\n      c: 2\n",
            [[1, {"b": 1, "c": 2}]],
        ),
        (
            "anchors, aliases, flow collections and block scalars",
            "- - &a x\n  - *a\n  - [1, {b: c}]\n  - |\n    text\n",
            [["x", "x", [1, {"b": "c"}], "text\n"]],
        ),
    ],
)
def test_compact_nested_block_sequences_parses(name: str, source: str, expected: object):
    """compact nested block sequences parses %s"""
    assert parse(source) == expected, name


def test_parses_yaml_1_2_2_example_8_15_block_sequence_entry_types():
    """parses YAML 1.2.2 example 8.15 (block sequence entry types)"""
    assert parse(
        "- # Empty\n- |\n block node\n- - one # Compact\n  - two # sequence\n"
        "- one: two # Compact mapping\n"
    ) == [None, "block node\n", ["one", "two"], {"one": "two"}]


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("less-indented nested entry", "- - 1\n - 2\n"),
        ("nested sequence on a mapping key line", "a: - - 1\n"),
        ("sequence on a mapping key line", "a: - 1\n"),
    ],
)
def test_compact_nested_block_sequences_rejects_a(name: str, source: str):
    """compact nested block sequences rejects a %s"""
    failure_message(source)


def test_refuses_a_line_of_dashes_in_linear_time():
    """(pyfect) each level reads its entry from the line in place, so a line of 200,000
    dashes is refused without copying the line per level"""
    assert "depth" in failure_message("- " * 200_000 + "1")


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("mapping value", "a: one\n  - two\n", {"a": "one - two"}),
        ("sequence item", "- one\n  - two\n", ["one - two"]),
        ("nested sequence item", "- - 1\n   - 2\n", [["1 - 2"]]),
    ],
)
def test_preserves_a_dash_in_a_plain_continuation_of_a(name: str, source: str, expected: object):
    """preserves a dash in a plain continuation of a %s"""
    assert parse(source) == expected, name


@pytest.mark.parametrize(
    ("marker", "suffix"), [("---", ""), ("---", " # comment"), ("...", ""), ("...", " # comment")]
)
def test_preserves_indented_marker_as_a_mapping_value(marker: str, suffix: str):
    """preserves indented %s%s as a mapping value"""
    assert parse(f"a:\n  {marker}{suffix}\n") == {"a": marker}
    assert parse(f"metadata:\n  a:\n    {marker}{suffix}\n") == {"metadata": {"a": marker}}


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("mapping", "# before\n--- # start\na: 1\n... # end\n# after\n", {"a": 1}),
        ("sequence", "---\n- one\n- two\n...\n", ["one", "two"]),
        ("plain scalar", "---\none\n...\n", "one"),
        ("empty document", "---\n...\n", None),
        ("anchored empty document", "--- &a\n...\n", None),
        ("%YAML 1.2 directive", "%YAML 1.2\n---\nDocument\n... # Suffix\n", "Document"),
    ],
)
def test_preserves_single_document_markers_around_a(name: str, source: str, expected: object):
    """preserves single-document markers around a %s"""
    assert parse(source) == expected, name


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("plain", "description: &text Deploy\n  and verify.\nalias: *text\n", "Deploy and verify."),
        (
            "single-quoted",
            "description: &text 'Deploy # first\n  # second' # end\nalias: *text\n",
            "Deploy # first # second",
        ),
        (
            "double-quoted",
            'description: &text "Deploy # first\n  # second" # end\nalias: *text\n',
            "Deploy # first # second",
        ),
    ],
)
def test_resolves_anchored_multiline_scalars(name: str, source: str, expected: str):
    """resolves anchored multiline %s scalars"""
    assert parse(source) == {"description": expected, "alias": expected}, name


def test_resolves_anchored_nested_indentless_sequences():
    """resolves anchored nested indentless sequences"""
    source = "metadata:\n  tools: &tools\n  - Read\n  - Bash\n  alias: *tools\n"
    assert parse(source) == {"metadata": {"tools": ["Read", "Bash"], "alias": ["Read", "Bash"]}}


def test_resolves_anchors_defined_inside_flow_collections():
    """resolves anchors defined inside flow collections"""
    source = (
        "mapping: {a: &value 1, b: *value}\nsequence: [&item one, *item, &empty, *empty]\n"
        "alias: *value\n"
    )
    assert parse(source) == {
        "mapping": {"a": 1, "b": 1},
        "sequence": ["one", "one", None, None],
        "alias": 1,
    }


@pytest.mark.parametrize("source", ["{a: &}", "[&item[1]]", "[&first &second 1]"])
def test_rejects_invalid_flow_anchor(source: str):
    """rejects invalid flow anchor %s"""
    failure_message(source)


def test_preserves_hashes_in_json_style_flow_strings_without_colon_spacing():
    """preserves hashes in JSON-style flow strings without colon spacing"""
    assert parse('{"description":"Deploy # now"} # end\n') == {"description": "Deploy # now"}


def test_preserves_hashes_in_single_and_double_quoted_flow_sequence_items():
    """preserves hashes in single- and double-quoted flow sequence items"""
    source = "descriptions: [\"Deploy # now\", 'Verify # later'] # end\n"
    assert parse(source) == {"descriptions": ["Deploy # now", "Verify # later"]}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("-   name: a\n    age: 1\n", [{"name": "a", "age": 1}]),
        (
            "items:\n-   name: a\n    age: 1\n-   name: b\n    age: 2\n",
            {"items": [{"name": "a", "age": 1}, {"name": "b", "age": 2}]},
        ),
    ],
    ids=["root sequence", "indentless sequence"],
)
def test_sequence_entry_mappings_indented_past_the_dash_parses(source: str, expected: object):
    """sequence entry mappings indented past the dash parses $name"""
    assert parse(source) == expected


@pytest.mark.parametrize(
    "source",
    ["-   name: a\n  age: 1\n", "-   name: a\n   age: 1\n"],
    ids=["two spaces", "three spaces"],
)
def test_rejects_a_later_key_indented_by(source: str):
    """rejects a later key indented by %s"""
    failure_message(source)


def test_rejects_a_tab_before_the_first_key():
    """rejects a tab before the first key"""
    assert "Tabs cannot be used for YAML indentation" in failure_message("- \tname: a\n   age: 1\n")


def test_merges_mappings_with_explicit_keys_and_earlier_sources_taking_precedence():
    """merges mappings with explicit keys and earlier sources taking precedence"""
    source = """base: &base {a: 1, b: 2}
other: &other {b: 3, c: 4}
block:
  c: 5
  <<: [*base, *other]
flow: {<<: *other, c: 5}
items:
  - <<: *base
    a: 5
"""
    result = parse(source)
    assert result == {
        "base": {"a": 1, "b": 2},
        "other": {"b": 3, "c": 4},
        "block": {"a": 1, "b": 2, "c": 5},
        "flow": {"b": 3, "c": 5},
        "items": [{"a": 5, "b": 2}],
    }
    assert list(result["flow"]) == ["b", "c"]


def test_treats_quoted_merge_keys_as_ordinary_keys():
    """treats quoted merge keys as ordinary keys"""
    assert parse("\"<<\": 1\nflow: {'<<': 2}\n") == {"<<": 1, "flow": {"<<": 2}}


@pytest.mark.parametrize("source", ["<<: 1\n", "{<<: [{a: 1}, 2]}", "<<: {a: 1}\n<<: {b: 2}\n"])
def test_rejects_invalid_merge_usage_in(source: str):
    """rejects invalid merge usage in %j"""
    failure_message(source)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("<<: 1\n", "Merge key values must be mappings at line 1"),
        ("{<<: [{a: 1}, 2]}", "Merge key values must be mappings at flow offset 16"),
        ("-   name: a\n  age: 1\n", "Unexpected indentation of 2 spaces at line 2"),
        ("<<: {a: 1}\n<<: {b: 2}\n", "Duplicate key '<<' at line 2"),
        ("a: 1\n<<: {a: 2}\na: 3\n", "Duplicate key 'a' at line 3"),
        ("- \tname: a\n", "Tabs cannot be used for YAML indentation at line 1"),
    ],
)
def test_merge_and_indentation_errors_give_effect_s_message(source: str, message: str):
    """(pyfect) printed by Effect 4.1.2 under Node"""
    assert failure_message(source) == message


def test_rejects_a_document_whose_merges_copy_more_than_100_000_keys():
    """rejects a document whose merges copy more than 100,000 keys"""
    lines = ["a0: &a0 {k0: 0}"]
    lines += [f"a{i}: &a{i} {{<<: *a{i - 1}, k{i}: {i}}}" for i in range(1, 600)]
    assert "merge" in failure_message("\n".join(lines) + "\n")


def test_gives_each_document_of_a_stream_its_own_merge_budget():
    """(pyfect) two documents that each merge 60,000 keys are read, and one is not"""
    keys = ", ".join(f"k{i}: {i}" for i in range(1000))
    document = f"b: &b {{{keys}}}\n" + "".join(f"m{i}: {{<<: *b}}\n" for i in range(60))
    assert len(parse_all(f"{document}---\n{document}")) == 2
    twice = document + "".join(f"n{i}: {{<<: *b}}\n" for i in range(60))
    assert "100000 keys" in failure_message(twice)


def test_merges_within_the_budget():
    """merges within the budget"""
    keys = ", ".join(f"k{i}: {i}" for i in range(50))
    lines = [f"base: &base {{{keys}}}", *(f"m{i}: {{<<: *base}}" for i in range(500))]
    result = parse("\n".join(lines) + "\n")
    assert len(result["m499"]) == 50


def test_keeps_ampersands_inside_plain_scalars():
    """keeps ampersands inside plain scalars"""
    assert parse("a: x &\nb: [y &]\n") == {"a": "x &", "b": ["y &"]}


def test_keeps_exclamation_marks_inside_plain_scalars():
    """keeps exclamation marks inside plain scalars"""
    assert parse("a: x!y\nb: hello!\n") == {"a": "x!y", "b": "hello!"}


def _flow(depth: int) -> str:
    return "[" * depth + "]" * depth


def _block(depth: int) -> str:
    return "\n".join(f"{' ' * i}k:" for i in range(depth))


@pytest.mark.parametrize("nested", [_flow, _block], ids=["flow", "block"])
def test_allows_1000_nested_collections(nested: Callable[[int], str]):
    """allows 1000 nested %s collections"""
    assert isinstance(yaml.parse(nested(1000)), Ok)


def test_counts_a_sequence_item_s_mapping_before_its_first_value():
    """counts a sequence item's mapping before its first value"""
    assert isinstance(yaml.parse(f"- k: {_flow(998)}\n"), Ok)
    assert "depth" in failure_message(f"- k: {_flow(999)}\n")


@pytest.mark.parametrize(
    ("nested", "deep"), [(_flow, 100_000), (_block, 5000)], ids=["flow", "block"]
)
def test_rejects_deeper_nesting(nested: Callable[[int], str], deep: int):
    """rejects deeper %s nesting"""
    assert "depth" in failure_message(nested(1001))
    assert "depth" in failure_message(nested(deep))


def test_parses_a_dash_followed_by_content_or_a_key_s_colon():
    """parses a dash followed by content or a key's colon"""
    assert parse("a: {-: [-1, -x, b - c]}\n") == {"a": {"-": [-1, "-x", "b - c"]}}


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a dash and a space before an item", "a: [- 1]\n"),
        ("a dash and a tab before an item", "a: [-\t1]\n"),
        ("a lone dash before a closing bracket", "a: [1, -]\n"),
        ("a dash and a space before a key's colon", "a: {- : 1}\n"),
        ("a block sequence entry in a multiline collection", "a: [\n  - 1\n]\n"),
    ],
)
def test_flow_plain_scalars_starting_with_a_dash_rejects(name: str, source: str):
    """flow plain scalars starting with a dash rejects %s"""
    failure_message(source)


def test_rejects_disallowed_leading_indicators_in_block_values():
    """rejects disallowed leading indicators in block values (Effect main, #12414)"""
    for source in (
        "a: @b\n",
        "a: `b\n",
        "a: > text\n",
        "a: |0\n",
        "a: |10\n  b\n",
        "a: ># comment\n  b\n",
        "a: , b\n",
        "a: ]\n",
        "a: }\n",
        "a: %b\n",
        "a:\n  @b\n",
        "a: &x `b\n",
        "- @b\n",
    ):
        both_failure_messages(source)


def test_rejects_disallowed_leading_indicators_in_block_keys():
    """rejects disallowed leading indicators in block keys (Effect main, #12414)"""
    for indicator in ("@", "`", "|", ">", ",", "]", "}", "%"):
        both_failure_messages(f"x: 1\n{indicator}a: b\n")


def test_rejects_disallowed_leading_indicators_in_flow_scalars():
    """rejects disallowed leading indicators in flow scalars (Effect main, #12414)"""
    for source in (
        "[@b]\n",
        "[`b]\n",
        "[|b]\n",
        "[>b]\n",
        "[%b]\n",
        "[a, b,#comment\n]\n",
        "{@a: b}\n",
        "{a: >b}\n",
    ):
        both_failure_messages(source)


def test_keeps_disallowed_indicators_inside_scalars_and_allowed_leading_punctuation():
    """keeps disallowed indicators inside scalars and allowed leading punctuation (Effect main, #12414)"""  # noqa: E501
    source = (
        "email: ada@example.com\npipe: a | b > c\nfolded: first\n  @second\n  | third\n"
        "listen: :8080\nrange: =1.2\noption: -x\nquestion: ?a\npath: ~/a\n"
        "flow: [a@b, c|d, e#f, :80, =1, -x, ?a, ~/a]\n"
    )
    assert parse(source) == {
        "email": "ada@example.com",
        "pipe": "a | b > c",
        "folded": "first @second | third",
        "listen": ":8080",
        "range": "=1.2",
        "option": "-x",
        "question": "?a",
        "path": "~/a",
        "flow": ["a@b", "c|d", "e#f", ":80", "=1", "-x", "?a", "~/a"],
    }


def test_rejects_empty_flow_sequence_entries():
    """rejects empty flow sequence entries (Effect main, #12414)"""
    for source in ("[a, , b]\n", "[ , a]\n", "[,]\n", "[a, , ]\n", "[\n  a,\n  ,\n  b\n]\n"):
        both_failure_messages(source)


def test_allows_a_single_trailing_comma_and_property_only_entries():
    """allows a single trailing comma and property-only entries (Effect main, #12414)"""
    assert parse("[a, ]\n") == ["a"]
    assert parse("[!!str , &x , : , a]\n") == ["", None, {"": None}, "a"]


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("a: 1\nb: @c\n", "Plain scalars cannot start with '@', quote the text at line 2"),
        ("[a, @b]", "Plain scalars cannot start with '@', quote the text at flow offset 4"),
        (
            "a: > text\n",
            "Invalid block scalar header, quote text that starts with '>' at line 1",
        ),
        ("[a, , b]", "Flow sequence entries cannot be empty at flow offset 4"),
        (
            "a: [- 1]",
            (
                "A flow plain scalar cannot start with '-' followed by white space or a flow"
                " indicator at flow offset 1"
            ),
        ),
        ("x: [a[, b]", "A flow plain scalar cannot contain '[' or '{' at flow offset 1"),
        (
            "{a:1}",
            (
                "Flow mapping key 'a:1' has no value, add a space after ':' or quote the key at"
                " flow offset 4"
            ),
        ),
        ("%YAML 1.1\n---\n", "Unsupported YAML version '1.1', only 1.2 is supported at line 1"),
        ("%TAG ! x\n---\n", "Unsupported YAML directive '%TAG' at line 1"),
        ("%YAML 1.2\na: 1\n", "Expected '---' after YAML directives at line 2"),
        ("%YAML 1.2\n", "Expected '---' after YAML directives at line 2"),
        ("%YAML 1.2\n%YAML 1.2\n---\n", "Duplicate %YAML directive at line 2"),
        (
            "a: !x 1\n",
            (
                "Unsupported YAML tag '!x', only the core tags !!str, !!int, !!float, !!bool,"
                " !!null, !!seq, !!map are supported"
            ),
        ),
        ("a: !!int x\n", "Scalar 'x' does not match the YAML tag !!int"),
        ("a: !!str [1]\n", "A collection does not match the YAML tag !!str"),
        ("a: !!map 1\n", "Node does not match the YAML tag !!map"),
        ('"a" b: 1\n', "Unexpected content after quoted YAML key at line 1"),
        ("a: - 1\n", "A block sequence cannot start on the same line as a mapping key or anchor"),
        ("&a b: 1\n", "Mapping keys cannot carry an anchor, tag or alias at line 1"),
        ("? a\n", "YAML explicit keys (`?`) are not supported at line 1"),
        (
            "a: 1\n---\n",
            "Expected a single YAML document, use parse_all to parse a document stream at line 2",
        ),
        (
            _flow(1001),
            "YAML collections exceed the maximum nesting depth of 1000 at flow offset 1000",
        ),
    ],
)
def test_says_what_is_wrong_in_effect_s_words(source: str, message: str):
    """(pyfect) the messages of Effect at 100139ba55"""
    assert failure_message(source) == message


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("single pairs in a flow sequence", "x: [a: 1, b]\n", {"x": [{"a": 1}, "b"]}),
        (
            "quoted pair keys followed directly by a colon",
            "x: [\"a\": 1, 'b':2]\n",
            {"x": [{"a": 1}, {"b": 2}]},
        ),
        ("a pair with an empty value", "x: [a: ]\n", {"x": [{"a": None}]}),
        ("a pair with a flow value", "x: [a: [1, 2]]\n", {"x": [{"a": [1, 2]}]}),
        ("colons that do not separate a pair", "x: [a:1, http://x]\n", {"x": ["a:1", "http://x"]}),
        (
            "flow mapping keys without values",
            "x: {enabled, debug: true}\n",
            {"x": {"enabled": None, "debug": True}},
        ),
        ("a multi-word key without a value", "x: {a b, c: 1}\n", {"x": {"a b": None, "c": 1}}),
        ("a last key without a value", "x: {a: 1, b}\n", {"x": {"a": 1, "b": None}}),
        (
            "a key without a value before a continuation line",
            "x: {a: 1, b\n  , c: 2}\n",
            {"x": {"a": 1, "b": None, "c": 2}},
        ),
    ],
)
def test_flow_implicit_pairs_and_keys_without_values_parses(
    name: str, source: str, expected: object
):
    """flow implicit pairs and keys without values parses %s"""
    assert parse(source) == expected, name


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a second separator in a sequence pair", "x: [a: b: c]\n"),
        ("a second separator after a sequence item", "x: [a, b: c: d]\n"),
        ("a second separator in a flow mapping value", "x: {a: b: c}\n"),
    ],
)
def test_flow_implicit_pairs_and_keys_without_values_rejects(name: str, source: str):
    """flow implicit pairs and keys without values rejects %s"""
    failure_message(source)


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("an opening bracket in a key without a value", "x: {a[}\n"),
        ("an opening brace in a key without a value", "x: {a{}\n"),
        ("an opening bracket in a sequence pair key", "x: [a[: 1]\n"),
        ("an opening bracket in a flow sequence value", "x: [a[, b]\n"),
        ("an opening brace in a flow mapping value", "x: {b: a{}\n"),
        ("a colon in a key without a value", "x: {a:1}\n"),
    ],
)
def test_rejects_with_parse_and_parse_all(name: str, source: str):
    """flow implicit pairs and keys without values rejects %s with parse and parseAll"""
    both_failure_messages(source)


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        (
            "an apostrophe after a colon in a key",
            "x: {a:'b: # note\n  42}\n",
            {"x": {"a:'b": 42}},
        ),
        (
            "a double quote after a colon in a key",
            'x: {a:"b: # note\n  42}\n',
            {"x": {'a:"b': 42}},
        ),
        (
            "an apostrophe after a colon in a sequence item",
            "x: [it:'s # note\n  ]\n",
            {"x": ["it:'s"]},
        ),
        (
            "a quoted key directly followed by a quoted value",
            "x: {\"a\":'b' # note\n  }\n",
            {"x": {"a": "b"}},
        ),
        (
            "a multiline quoted key directly followed by a quoted value",
            "x: {\"a\n  b\":'c # d'}\ny: {'e\n  f':\"g # h\"}\n",
            {"x": {"a b": "c # d"}, "y": {"e f": "g # h"}},
        ),
        (
            "a quoted key whose adjacent quoted value starts the next line",
            "x: {\"a\"\n  :'b # c'}\ny: {'d' # k\n  :\"e # f\"}\n",
            {"x": {"a": "b # c"}, "y": {"d": "e # f"}},
        ),
        (
            "a comment between a key with a colon and its value",
            "x: {http://example.com # endpoint\n  : 1}\n",
            {"x": {"http://example.com": 1}},
        ),
    ],
)
def test_reads_with_parse_and_parse_all(name: str, source: str, expected: object):
    """reads %s with parse and parseAll"""
    assert parse(source) == expected
    assert parse_all(source) == [expected]


def test_rejects_an_empty_key_without_a_value():
    """rejects an empty key without a value"""
    both_failure_messages("x: {, a: 1}\n")


def test_keeps_flow_indicators_and_colons_in_quoted_keys_and_values():
    """keeps flow indicators and colons in quoted keys and values"""
    source = 'x: {"a[", \'b{\', "c:1", d: 1, http://e: 2}\ny: ["a[": 1]\nz: ["a[", {b: \'c{\'}]\n'
    expected = {
        "x": {"a[": None, "b{": None, "c:1": None, "d": 1, "http://e": 2},
        "y": [{"a[": 1}],
        "z": ["a[", {"b": "c{"}],
    }
    assert parse(source) == expected
    assert parse_all(source) == [expected]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("x: {http://e: 2}\n", {"x": {"http://e": 2}}),
        ("x: {a:b: c}\n", {"x": {"a:b": "c"}}),
        ("x: [a: 1, b:c: d]\n", {"x": [{"a": 1}, {"b:c": "d"}]}),
    ],
)
def test_ends_a_flow_key_at_the_colon_that_separates_it(source: str, expected: object):
    """(pyfect) pyfect 0.7 split a flow key at its first ``:`` (``{http://e: 2}`` was
    ``{"http": "//e: 2"}``); a ``:`` followed by a space ends it, as in YAML"""
    assert parse(source) == expected


def test_reads_a_key_of_many_colons_in_linear_time():
    """(pyfect) a key of 100,000 colons before its ``: `` is read once"""
    key = "a:" * 100_000
    assert parse(f"{{{key}b: 1}}") == {f"{key}b": 1}


def test_reads_quoted_keys_that_start_with_a_property_indicator_as_text():
    """reads quoted keys that start with a property indicator as text"""
    source = (
        '"&a": 1\n\'*k\': 2\n"!x": 3\nflow: {"&b": 4, \'*c\': 5, "!!str": 6}\npair: ["&d": 7]\n'
    )
    expected = {
        "&a": 1,
        "*k": 2,
        "!x": 3,
        "flow": {"&b": 4, "*c": 5, "!!str": 6},
        "pair": [{"&d": 7}],
    }
    assert parse(source) == expected
    assert parse_all(source) == [expected]
    printed = {"&a": 1, "*k": 2, "!x": 3, "!!str": {"&b": 4}}
    assert parse(yaml.stringify(printed).get_or_raise()) == printed


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [("hex", "{0x10: 1}\n", {"16": 1}), ("null", "{null: 1}\n", {"": 1})],
)
def test_converts_flow_keys_like_block_keys(name: str, source: str, expected: object):
    """converts %s flow keys like block keys"""
    assert parse(source) == expected, name


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("?: 1\n", {"?": 1}),
        ("x: {?: 1}\n", {"x": {"?": 1}}),
        ("x: [?: 1]\n", {"x": [{"?": 1}]}),
    ],
)
def test_reads_before_an_adjacent_colon_as_a_plain_key_in(source: str, expected: object):
    """reads ? before an adjacent colon as a plain key in %j"""
    assert parse(source) == expected
    assert parse_all(source) == [expected]


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("a root entry", "-\t1\n", [1]),
        ("a later entry", "- 1\n-\t2\n", [1, 2]),
        ("an empty entry", "-\t\n- 2\n", [None, 2]),
        ("an indentless mapping value", "a:\n-\t1\n", {"a": [1]}),
        ("a compact nested entry", "- -\t1\n", [[1]]),
    ],
)
def test_tab_after_a_sequence_dash_parses(name: str, source: str, expected: object):
    """tab after a sequence dash parses %s"""
    assert parse(source) == expected, name


@pytest.mark.parametrize(
    ("name", "source"), [("compact nested sequence", "-\t- 1\n"), ("compact mapping", "-\tk: v\n")]
)
def test_rejects_a_tab_before_a(name: str, source: str):
    """rejects a tab before a %s"""
    assert "Tabs cannot be used for YAML indentation" in failure_message(source)


@pytest.mark.parametrize(
    ("name", "source"),
    [("mapping key line", "a: -\t1\n"), ("document start line", "--- -\t1\n")],
)
def test_rejects_a_sequence_on_the(name: str, source: str):
    """rejects a sequence on the %s"""
    failure_message(source)


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        ("trailing a plain value", "a: x \xa0 \n", {"a": "x \xa0"}),
        ("leading a plain value", "a: \xa0x\n", {"a": "\xa0x"}),
        ("before a hash", "a: x\xa0#y\n", {"a": "x\xa0#y"}),
        ("in a block key", "x\xa0: 1\n", {"x\xa0": 1}),
        ("on a plain continuation line", "a: x\n  \xa0\n  y\n", {"a": "x \xa0 y"}),
        ("at a quoted continuation", 'a: "x\n  \xa0y"\n', {"a": "x \xa0y"}),
        ("in flow keys and values", "{a\xa0: [\xa0b, c\xa0]}\n", {"a\xa0": ["\xa0b", "c\xa0"]}),
        ("as a line separator", "a: x\u2028\n", {"a": "x\u2028"}),
        ("on a document start line", "--- \xa0a\n", "\xa0a"),
        (
            "in anchored values",
            'a: &k \u2028x\nb: *k\nc: &q "\u2029y"\nd: *q\n',
            {"a": "\u2028x", "b": "\u2028x", "c": "\u2029y", "d": "\u2029y"},
        ),
    ],
)
def test_keeps_nbsp_and_u_2028(name: str, source: str, expected: object):
    """keeps NBSP and U+2028 %s"""
    assert parse(source) == expected, name


@pytest.mark.parametrize(
    ("name", "source", "expected"),
    [
        (
            "!!str",
            "a: !!str 123\nb: !!str true\nc: !!str ~\nd: !!str\n",
            {"a": "123", "b": "true", "c": "~", "d": ""},
        ),
        (
            "!!int",
            'a: !!int 0x10\nb: !!int "42"\nc: !!int -7\nd: !!int 0o17\n',
            {"a": 16, "b": 42, "c": -7, "d": 15},
        ),
        (
            "!!float",
            'a: !!float 1\nb: !!float "2.5"\nc: !!float -.Inf\nd: !!float 1e3\n',
            {"a": 1, "b": 2.5, "c": float("-inf"), "d": 1000},
        ),
        (
            "!!bool",
            'a: !!bool true\nb: !!bool "false"\nc: !!bool True\n',
            {"a": True, "b": False, "c": True},
        ),
        (
            "!!null",
            'a: !!null ~\nb: !!null\nc: !!null ""\nd: !!null Null\n',
            {"a": None, "b": None, "c": None, "d": None},
        ),
        (
            "!!seq and !!map",
            "a: !!seq\n- 1\nb: !!seq [2]\nc: !!map\n  d: 1\ne: !!map {f: 2}\n",
            {"a": [1], "b": [2], "c": {"d": 1}, "e": {"f": 2}},
        ),
        ("a document root tag", "--- !!seq\n- 1\n", [1]),
        (
            "tags in flow collections",
            "- !!int 1\n- [!!str 1, !!bool false]\n- {a: !!null }\n",
            [1, ["1", False], {"a": None}],
        ),
        (
            "empty flow scalars",
            "a: {b: !!str}\nc: [!!str , x]\n",
            {"a": {"b": ""}, "c": ["", "x"]},
        ),
        (
            "anchors before and after tags",
            'a: !!str &x 1\nb: *x\nc: &y !!int "7"\nd: *y\n',
            {"a": "1", "b": "1", "c": 7, "d": 7},
        ),
        (
            "block and quoted scalars",
            "a: !!str |\n  x\nb: !!str 'y'\n",
            {"a": "x\n", "b": "y"},
        ),
        ("a root quoted scalar with a colon", '!!str "x: y"\n', "x: y"),
        ("a quoted sequence item with a colon", '- !!str "x: y"\n', ["x: y"]),
        (
            "quoted scalars with a hash",
            'a: !!str "x # y"\nb: [!!str "x # y"]\n',
            {"a": "x # y", "b": ["x # y"]},
        ),
        ("a root flow mapping", "!!map {a: 1}\n", {"a": 1}),
        ("a tag before the end of a flow sequence", "a: [!!str]\n", {"a": [""]}),
        ("a quoted ampersand", 'a: !!str "&"\n', {"a": "&"}),
        (
            "properties split across lines",
            'a: !!str\n  &a 0x10\nb: *a\nc: !!int\n  &c "7"\nd: *c\n',
            {"a": "0x10", "b": "0x10", "c": 7, "d": 7},
        ),
        (
            "properties on later lines before an indentless sequence",
            (
                "a: !!seq\n  &a\n- 1\nb: *a\nc: &c\n  !!seq\n- 2\nd: *c\n"
                "e:\n  !!seq &e\n- 3\nf: *e\n"
            ),
            {"a": [1], "b": [1], "c": [2], "d": [2], "e": [3], "f": [3]},
        ),
    ],
)
def test_tags_resolves(name: str, source: str, expected: object):
    """tags resolves %s"""
    assert parse(source) == expected


def test_reads_a_tagged_number_in_its_python_type():
    """(pyfect) ``!!float 1`` is a ``float`` and ``!!int "42"`` an ``int``"""
    values = parse('[!!float 1, !!int "42", !!int 0x10, !!float .nan]')
    assert [type(value) for value in values] == [float, int, int, float]


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("local tag", "a: !custom x\n"),
        ("non-specific tag", "a: ! x\n"),
        ("verbatim tag", "a: !<tag:yaml.org,2002:str> x\n"),
        ("YAML 1.1 !!binary tag", "a: !!binary aGk=\n"),
        ("YAML 1.1 !!timestamp tag", "a: !!timestamp 2001-12-14\n"),
        ("unknown !! tag", "a: !!foo x\n"),
    ],
)
def test_tags_rejects_a(name: str, source: str):
    """tags rejects a %s"""
    assert "tag" in failure_message(source)


@pytest.mark.parametrize(
    ("tag", "source"),
    [
        ("!!int", "a: !!int x\n"),
        ("!!int", "a: !!int 1.5\n"),
        ("!!float", "a: !!float x\n"),
        ("!!float", "a: !!float 0x10\n"),
        ("!!bool", "a: !!bool yes\n"),
        ("!!null", "a: !!null x\n"),
        ("!!str", "a: !!str [1]\n"),
        ("!!seq", "a: !!seq {b: 1}\n"),
        ("!!seq", "a: !!seq x\n"),
        ("!!map", "a: !!map [1]\n"),
        ("!!map", "a: !!map\n"),
    ],
)
def test_rejects_content_that_does_not_match(tag: str, source: str):
    """rejects content that does not match %s in %j"""
    assert f"tag {tag}" in failure_message(source)


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("a second tag on a block key", "!!str !!int 1: value\n"),
        ("an explicit key after a tag", "!!str ? bad: value\n"),
        ("two anchors after a flow tag", "[!!str &a &b foo, *a, *b]\n"),
        ("a tagged alias on the next line", "a: &a 42\nb: !!str\n  *a\n"),
        ("a second tag on the next line", "a: !!str\n  !!int 1\n"),
        ("a second anchor on the next line", "a: &x\n  &y 1\n"),
        ("flow content directly after a tag", "{a: !!seq[1]}\n"),
        ("a scalar tag on a flow sequence key", "!!str [1]: value\n"),
        ("a scalar tag on a flow sequence key in a flow mapping", "{!!str [1]: value}\n"),
        ("a scalar tag on a flow mapping key", "!!str {k: 1}: value\n"),
        ("an empty anchor after a tag and anchor", "a: !!str &a &\nb: *a\n"),
        ("an empty anchor after a tag", "a: !!str &\n"),
        ("an empty anchor", "a: &\n"),
        ("an empty anchor before content", "a: & x\n"),
        ("an empty anchor on a key", "& : 1\n"),
    ],
)
def test_tags_rejects(name: str, source: str):
    """tags rejects %s"""
    failure_message(source)


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("an alias block key", "a: &k key\n*k : 1\n"),
        ("an alias flow key", "a: &n 1\nb: {*n : 2}\n"),
        ("an alias with a colon in its name", "a: &a:b key\nb: {*a:b : 1}\n"),
        ("an alias of a collection", "a: &k [1]\n*k : 2\n"),
        ("an alias that resolves to <<", 'a: &k "<<"\nb: {*k : {x: 1}}\n'),
        ("an anchored block key", "&k foo: 1\n"),
        ("an anchored flow key", "a: {&f bar: 2}\n"),
        ("an anchored flow key that converts", "{&a 0x10: 1}\n"),
        ("an anchored merge key", "&a <<: {x: 1}\n"),
        ("an anchored flow merge key", "b: {&c <<: {y: 2}, z: 3}\n"),
        ("a tagged block key", "!!str 1: x\n"),
        ("a tagged quoted block key", '!!str "[1]": a\n'),
        ("a tagged flow key", "{!!str foo: 1}\n"),
        ("an anchored flow sequence pair key", "x: [&k a: 1]\n"),
        ("a tagged flow sequence pair key", "x: [!!str a: 1]\n"),
        ("a tagged empty flow key without a value", "x: {!!str , a: 1}\n"),
        ("an anchored empty flow key without a value", "x: {&m , c: 1}\n"),
    ],
)
def test_mapping_key_properties_rejects_with_parse_and_parse_all(name: str, source: str):
    """mapping key properties rejects %s with parse and parseAll"""
    for message in both_failure_messages(source):
        assert "cannot carry an anchor, tag or alias" in message


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("block scalar key", "? a\n: 1\n"),
        ("block collection key", "? [a, b]\n: 1\n"),
        ("flow mapping key", "{? a : 1}\n"),
        ("empty block key", "? : 1\n"),
    ],
)
def test_explicit_keys_rejects_a(name: str, source: str):
    """explicit keys rejects a %s"""
    assert "explicit key" in failure_message(source)


def test_joins_the_escapes_of_a_surrogate_pair_and_refuses_a_code_point_past_unicode():
    """(pyfect) two ``\\u`` escapes of a surrogate pair are one character, as in a JavaScript
    string, and a ``\\U`` escape past U+10FFFF fails"""
    # In ASCII: pytest-xdist cannot send a failure that holds half a pair.
    assert ascii(parse(r'"\ud83d\ude00 \U0001F600"')) == r"'\U0001f600 \U0001f600'"
    assert ascii(parse(r'"\ud83d"')) == r"'\ud83d'"
    assert failure_message(r'"\U00110000"') == "Invalid code point 1114112"


def test_reads_a_mapping_or_sequence_value_after_its_properties():
    """(pyfect) an anchored collection is the value once its tag is checked"""
    assert parse("a: &x !!map\n  b: 1\nc: *x\n") == {"a": {"b": 1}, "c": {"b": 1}}
