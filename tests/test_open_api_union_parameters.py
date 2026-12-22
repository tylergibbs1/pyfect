"""The parameters ``openapi.from_api`` documents for a union of structs (Effect-TS/effect#11982,
whose generator half has no pyfect counterpart)."""

from typing import Any

import pytest
from oracle._http_api import struct

from pyfect import schema as S
from pyfect.http_api import endpoint as ep
from pyfect.http_api import openapi
from pyfect.http_api.api import HttpApi
from pyfect.http_api.group import HttpApiGroup

TEXT = struct({"kind": S.Literal("text"), "text": S.String, "limit": S.String}, optional=["limit"])
STRING = {"type": "string"}


def _parameters(endpoint: Any) -> list[dict[str, Any]]:
    api = HttpApi.make("Api").add(HttpApiGroup.make("test").add(endpoint))
    [path] = openapi.from_api(api)["paths"].values()
    return path["get"]["parameters"]


def _query(*members: Any) -> list[tuple[str, bool, Any]]:
    """Name, required and schema of each parameter of a query that is a union of ``members``."""
    parameters = _parameters(ep.get("search", "/search", query=S.Union(*members)))
    assert {p["in"] for p in parameters} == {"query"}
    return [(p["name"], p["required"], p["schema"]) for p in parameters]


def test_documents_the_properties_of_every_member_of_a_union_parameter_schema() -> None:
    """documents the properties of every member of a union parameter schema"""
    tag = struct({"kind": S.Literal("tag"), "tag": S.String, "text": S.Never}, optional=["text"])
    assert _query(TEXT, tag) == [
        ("kind", True, {"type": "string", "enum": ["text", "tag"]}),
        ("text", False, STRING),
        ("limit", False, STRING),
        ("tag", False, STRING),
    ]


def test_a_property_is_required_when_every_member_requires_it() -> None:
    page = struct({"q": S.String, "page": S.String})
    assert _query(page, struct({"q": S.String, "page": S.String}, optional=["page"])) == [
        ("q", True, STRING),
        ("page", False, STRING),
    ]


def test_members_that_agree_on_a_property_document_its_schema_once() -> None:
    def short() -> Any:
        return S.String.check(S.is_max_length(3))

    [(_, _, one)] = _query(struct({"q": short()}))
    assert _query(struct({"q": short()}), struct({"q": short(), "r": S.String})) == [
        ("q", True, one),
        ("r", False, STRING),
    ]
    [(_, _, either)] = _query(struct({"q": short()}), struct({"q": S.Literal("all")}))
    assert either == {"anyOf": [one, {"type": "string", "enum": ["all"]}]}


def test_a_property_every_member_forbids_is_left_out() -> None:
    never = struct({"q": S.String, "no": S.Never}, optional=["no"])
    assert _query(never, never) == [("q", True, STRING)]


class Paged(S.Class, identifier="Paged"):
    """A member as a schema class; its default makes ``page`` optional on the wire."""

    page: str = S.field(S.String, default="1")


def test_members_are_read_as_encoded() -> None:
    renamed = struct({"token": S.String}).pipe(S.encode_keys({"token": "tok"}))
    assert _query(renamed, Paged, S.suspend(lambda: struct({"n": S.String}))) == [
        ("tok", False, STRING),
        ("page", False, STRING),
        ("n", False, STRING),
    ]


@pytest.mark.parametrize("location", ["headers", "params", "payload"])
def test_every_kind_of_parameter_documents_a_union(location: str) -> None:
    union = S.Union(struct({"id": S.String, "a": S.String}), struct({"id": S.String}))
    path = "/x/:id/:a?" if location == "params" else "/x"
    options: Any = {location: union}
    names = [p["name"] for p in _parameters(ep.get("x", path, **options))]
    assert names == ["id", "a"]


def test_a_member_that_takes_any_name_makes_the_others_properties_optional() -> None:
    assert _query(TEXT, S.Record(S.String, S.String)) == [
        ("kind", False, {"type": "string", "enum": ["text"]}),
        ("text", False, STRING),
        ("limit", False, STRING),
    ]
