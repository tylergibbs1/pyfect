"""Ports of Effect's ``test/ai/Skill.test.ts``: a standalone Agent Skill value.

Each test's docstring is the Effect test title. Effect's ``Uint8Array`` files
are ``bytes``; its ``1n`` (a bigint, not JSON) frontmatter value is a
``set``; ``Schema.fromJsonString(Schema.toCodecJson(Skill))`` is
``S.from_json_string(S.to_codec_json(skill.Skill))``.
"""

from __future__ import annotations

from typing import Any

import pytest

from pyfect import schema as S
from pyfect import testing
from pyfect.ai import skill
from pyfect.errors import IllegalArgumentError

PNG = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])


def test_validates_frontmatter_and_file_paths_on_construction():
    """validates frontmatter and file paths on construction"""
    refunds = skill.make(
        frontmatter={"name": "refunds", "description": "Process customer refunds"},
        instructions="Read references/policy.md before issuing a refund.",
    )
    assert isinstance(refunds, skill.Skill)
    assert refunds.files == {}

    with pytest.raises(S.SchemaError):
        skill.make(
            frontmatter={"name": "Bad_Name", "description": "Process customer refunds"},
            instructions="",
        )

    not_json: Any = {1}
    with pytest.raises(S.SchemaError):
        skill.make(
            frontmatter={
                "name": "refunds",
                "description": "Process customer refunds",
                "revision": not_json,
            },
            instructions="",
        )

    for path in ("../secret.txt", "C:/notes.txt", "SKILL.md"):
        with pytest.raises(S.SchemaError):
            skill.make(
                frontmatter={"name": "refunds", "description": "Process customer refunds"},
                instructions="",
                files={path: "secret"},
            )


@testing.effect
def test_round_trips_through_to_files_and_from_files_and_rejects_invalid_file_bundles():
    """round-trips through toFiles and fromFiles, and rejects invalid file bundles"""
    refunds = skill.make(
        frontmatter={
            "name": "refunds",
            "description": "yes: it's #1",
            "metadata": {"version": "1.0"},
            "#note": "retain",
        },
        instructions="Read references/policy.md before issuing a refund.",
        files={
            "references/policy.md": "Refunds over $100 require approval.",
            "assets/logo.png": PNG,
            "__proto__": "proto-file",
        },
    )

    round_tripped = yield from skill.from_files(skill.to_files(refunds))
    assert round_tripped == refunds
    assert "__proto__" in round_tripped.files

    missing_skill_md = yield from skill.from_files({"references/policy.md": "orphan"}).flip()
    assert isinstance(missing_skill_md, IllegalArgumentError)

    bad_frontmatter = yield from skill.from_files(
        {"SKILL.md": "---\nname: Bad_Name\ndescription: bad\n---\n\nBody"}
    ).flip()
    assert isinstance(bad_frontmatter, IllegalArgumentError)

    malformed_yaml = yield from skill.from_files(
        {"SKILL.md": ("---\nname: refunds\ndescription: > Use when refunding\n---\n\nBody")}
    ).flip()
    assert malformed_yaml.message == (
        "SKILL.md has invalid YAML frontmatter: Invalid block scalar header, "
        "quote text that starts with '>' at line 3"
    )


@testing.effect
def test_round_trips_text_and_binary_files_through_json():
    """round-trips text and binary files through JSON"""
    refunds = skill.make(
        frontmatter={"name": "refunds", "description": "Process customer refunds"},
        instructions="Read references/policy.md before issuing a refund.",
        files={
            "references/policy.md": "Refunds over $100 require approval.",
            "assets/logo.png": PNG,
        },
    )

    codec = S.from_json_string(S.to_codec_json(skill.Skill))
    encoded = yield from S.encode_effect(codec)(refunds)
    decoded = yield from S.decode_unknown_effect(codec)(encoded)

    assert isinstance(decoded, skill.Skill)
    assert isinstance(decoded.files["assets/logo.png"], bytes)
    assert decoded == refunds


# --- cases Effect's tests leave open --------------------------------------------------


def test_to_files_writes_skill_md_first_with_json_encoded_frontmatter():
    refunds = skill.make(
        frontmatter={"name": "refunds", "description": "Process refunds"},
        instructions="Body\n",
        files={"references/policy.md": "Policy"},
    )
    assert skill.to_files(refunds) == {
        "SKILL.md": '---\n"name": "refunds"\n"description": "Process refunds"\n---\n\nBody\n',
        "references/policy.md": "Policy",
    }


@testing.effect
def test_from_files_reads_a_hand_written_skill_md_from_bytes():
    parsed = yield from skill.from_files(
        {"SKILL.md": b"\xef\xbb\xbf---\r\nname: refunds\r\ndescription: Refund\r\n---\r\n\r\nBody"}
    )
    assert parsed.frontmatter == {"name": "refunds", "description": "Refund"}
    assert parsed.instructions == "Body"


@testing.effect
def test_from_files_rejects_a_skill_md_that_is_not_utf_8_or_has_no_frontmatter():
    not_utf8 = yield from skill.from_files({"SKILL.md": b"\xff"}).flip()
    assert str(not_utf8) == "SKILL.md is not valid UTF-8"
    no_frontmatter = yield from skill.from_files({"SKILL.md": "Body"}).flip()
    missing = "SKILL.md must begin with YAML frontmatter holding a mapping"
    assert str(no_frontmatter) == missing
    no_mapping = yield from skill.from_files({"SKILL.md": "---\n- a\n---\nBody"}).flip()
    assert str(no_mapping) == missing
    unsafe = yield from skill.from_files(
        {"SKILL.md": skill.to_files(_refunds())["SKILL.md"], "a//b": "x"}
    ).flip()
    assert 'Invalid skill file path "a//b"' in str(unsafe)


@testing.effect
def test_from_files_reads_deep_frontmatter_and_infinities_as_json():
    """(pyfect) deeper than Python's recursion limit allows; JSON has no infinity or NaN"""
    deep = "[" * 998 + "]" * 998
    parsed = yield from skill.from_files(
        {
            "SKILL.md": (
                "---\nname: refunds\ndescription: Refund\n"
                f"x-deep: {deep}\nx-limits: [.inf, .nan, 1.5]\n---\n"
            )
        }
    )
    assert parsed.frontmatter["x-limits"] == [None, None, 1.5]
    level: Any = parsed.frontmatter["x-deep"]
    for _ in range(997):
        (level,) = level
    assert level == []


@testing.effect
def test_from_files_refuses_frontmatter_whose_aliases_grow_past_what_json_carries():
    """(pyfect) each line repeats the one before ten times, so JSON, which has no aliases,
    would hold 10**30 strings; Effect's ``JSON.stringify`` throws there"""
    lines = ["x0: &x0 [a]"]
    lines += [f"x{i}: &x{i} [{', '.join([f'*x{i - 1}'] * 10)}]" for i in range(1, 31)]
    frontmatter = "\n".join(["name: refunds", "description: Refund", *lines])
    refused = yield from skill.from_files({"SKILL.md": f"---\n{frontmatter}\n---\n"}).flip()
    assert str(refused) == "SKILL.md frontmatter cannot be converted to JSON"


def _refunds() -> skill.Skill:
    return skill.make(
        frontmatter={"name": "refunds", "description": "Process refunds"}, instructions=""
    )


def test_the_json_codec_writes_bytes_as_base64_objects_and_text_as_strings():
    refunds = skill.make(
        frontmatter={"name": "refunds", "description": "Process refunds"},
        instructions="",
        files={"logo.png": PNG, "policy.md": "Policy"},
    )
    encoded = S.encode_sync(S.to_codec_json(skill.Skill))(refunds)
    assert encoded == {
        "frontmatter": {"name": "refunds", "description": "Process refunds"},
        "instructions": "",
        "files": {"logo.png": {"base64": "iVBORw0KGgo="}, "policy.md": "Policy"},
    }
