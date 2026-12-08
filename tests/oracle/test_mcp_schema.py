"""Ports of Effect's ``test/ai/McpSchema.test.ts``.

Each test's docstring is the Effect test title. MCP values are TypedDicts
in their JSON wire form, so a schema's decode and encode are inverses on
plain dicts.
"""

from __future__ import annotations

from typing import Any

import pytest

from pyfect import schema as S
from pyfect.ai import mcp_schema as M


def _round_trip(schema: Any, value: object) -> object:
    return S.encode_unknown_sync(schema)(S.decode_unknown_sync(schema)(value))


def test_round_trips_tool_schemas_with_object_or_boolean_properties():
    """should round-trip tool schemas when properties contain object or boolean schemas"""
    input_schema = {
        "type": "object",
        "properties": {"forbidden": False, "anything": True, "text": {"type": "string"}},
    }
    assert _round_trip(M.TOOL_JSON, input_schema) == input_schema
    with pytest.raises(S.SchemaError):
        S.decode_unknown_sync(M.TOOL_JSON)({"type": "object", "properties": {"invalid": None}})


def test_checks_the_digest_and_size_of_a_skill_resource():
    """should check the digest and size of a skill resource"""
    decode = S.decode_unknown_sync(M.SKILL_RESOURCE)
    valid = {"uri": "skill://refunds/SKILL.md", "digest": f"sha256:{'0' * 64}", "size": 0}
    assert decode(valid) == valid
    for invalid in [
        {**valid, "digest": f"sha256:{'A' * 64}"},
        {**valid, "digest": "sha256:0"},
        {**valid, "size": -1},
    ]:
        with pytest.raises(S.SchemaError):
            decode(invalid)


def test_preserves_custom_request_metadata():
    """should preserve custom metadata when a request is decoded and encoded"""
    progresses: list[dict[str, object]] = [
        {},
        {"progressToken": "progress-1"},
        {"progressToken": 1},
    ]
    for progress in progresses:
        request = {
            "_meta": {
                **progress,
                "marker": "request",
                "custom": {"values": [None, True, 42, "value"]},
            }
        }
        assert _round_trip(M.REQUEST_META, request) == request


def test_create_message_metadata_may_be_omitted():
    """allows create-message metadata to be omitted"""
    S.decode_unknown_sync(M.CREATE_MESSAGE.payload_schema)({"messages": [], "maxTokens": 1})


def test_create_message_metadata_must_be_an_object():
    """requires create-message metadata to be an object"""
    with pytest.raises(S.SchemaError):
        S.decode_unknown_sync(M.CREATE_MESSAGE.payload_schema)(
            {"messages": [], "maxTokens": 1, "metadata": "invalid"}
        )


def test_preserves_every_elicitation_enum_form():
    """should preserve November elicitation enum forms and option metadata"""
    request = {
        "mode": "form",
        "message": "Choose values",
        "requestedSchema": {
            "type": "object",
            "properties": {
                "untitled": {"type": "string", "enum": ["one", "two"]},
                "titled": {
                    "type": "string",
                    "oneOf": [
                        {
                            "const": "one",
                            "title": "One",
                            "description": "Option one",
                            "x-openai-thumbnail": "https://example.com/one.png",
                        }
                    ],
                },
                "multi": {
                    "type": "array",
                    "items": {
                        "anyOf": [
                            {
                                "const": "two",
                                "title": "Two",
                                "description": "Option two",
                                "x-openai-thumbnail": "https://example.com/two.png",
                            }
                        ]
                    },
                },
                "legacy": {"type": "string", "enum": ["one"], "enumNames": ["One"]},
            },
        },
    }
    assert _round_trip(M.ELICIT_REQUEST_FORM_PARAMS, request) == request


def test_preserves_enum_properties_in_elicitation_schemas():
    """ai/McpServer/McpProtocol.test.ts: MCP v2025-06-18 schema / preserves enum properties in
    elicitation schemas

    Effect's is 2025-06-18's own payload schema; pyfect has one for every revision."""
    request = {
        "message": "Pick one",
        "requestedSchema": {
            "type": "object",
            "properties": {
                "color": {
                    "type": "string",
                    "enum": ["red", "green"],
                    "enumNames": ["Red", "Green"],
                },
                "note": {"type": "string", "maxLength": 10},
            },
        },
    }
    decoded = S.decode_unknown_sync(M.ELICIT.payload_schema)(request)
    assert decoded == request
    assert _round_trip(M.ELICIT.payload_schema, request) == request


def test_round_trips_an_implementation_with_icons():
    """round-trips an implementation with icons"""
    implementation = {
        "name": "server",
        "version": "1.0.0",
        "icons": [{"src": "https://example.com/icon.png"}],
    }
    assert _round_trip(M.IMPLEMENTATION, implementation) == implementation
