"""``elements`` paths in Clark notation (``{uri}local``), from Effect #10684: what a path
matches, in more cases than Effect's two tests (``tests/oracle/test_xml.py``).
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest

import pyfect as fx
from pyfect import stream, testing
from pyfect.encoding import xml
from pyfect.encoding.xml import Element, EndElement, Event, StartElement, Text, XmlError
from pyfect.result import Err, Ok

DOCUMENT = (
    "<r xmlns:x='urn:a}b' xmlns:y='urn:a}b'><x:item><y:child/></x:item><y:item/><item/><other/></r>"
)
SCOPES = (
    "<r xmlns='urn:d' xmlns:p='urn:a'>"
    "<item id='1' xmlns:q='urn:q' q:id='0'/>"
    "<p:item id='2'/>"
    "<p:item id='3' xmlns:p='urn:b'><p:item id='4'/></p:item>"
    "<p:item id='5'/>"
    "<item id='6' xmlns=''/>"
    "<item id='7'/></r>"
)


def _collect(
    chunks: list[str], path: list[str], *, max_element_size: float | None = None, **decoding: Any
) -> fx.Effect[list[Element], XmlError]:
    return (
        stream.from_iterable(chunks, chunk_size=1)
        .pipe_through_channel(xml.decode_string(**decoding))
        .pipe_through_channel(xml.elements(path, max_element_size=max_element_size))
        .run_collect()
    )


def _strict(document: str, *path: str) -> fx.Effect[list[Element], XmlError]:
    return _collect([document], list(path), namespaces="strict")


def _written(elements: list[Element]) -> list[Element]:
    """``elements`` as they are in the document, without their resolved names."""
    return [
        Element(
            element.name,
            element.attributes,
            tuple(
                child if isinstance(child, str) else _written([child])[0]
                for child in element.children
            ),
        )
        for element in elements
    ]


def _from_events(events: list[Event], *path: str) -> fx.Effect[list[Element], XmlError]:
    return stream.from_iterable(events).pipe_through_channel(xml.elements(list(path))).run_collect()


def _splits(document: str) -> Iterator[list[str]]:
    yield list(document)
    for i in range(len(document) + 1):
        yield [document[:i], document[i:]]


@pytest.mark.parametrize(
    ("segment", "names"),
    [
        ("{*}item", ["x:item", "y:item", "item"]),
        ("{}item", ["item"]),
        ("{urn:a}b}item", ["x:item", "y:item"]),
        ("{urn:a}item", []),
        ("{urn:a}b}child", []),
        ("{URN:A}b}item", []),
        ("{ * }item", []),
        ("x:item", ["x:item"]),
        ("item", ["item"]),
        ("*", ["x:item", "y:item", "item", "other"]),
    ],
)
@testing.effect
def test_a_segment_matches_the_resolved_name(segment: str, names: list[str]) -> Any:
    found = yield from _strict(DOCUMENT, "r", segment)
    assert [element.name for element in found] == names


@testing.effect
def test_a_collected_element_has_its_names_as_written() -> Any:
    assert _written((yield from _strict(DOCUMENT, "r", "{urn:a}b}item"))) == [
        Element("x:item", {}, (Element("y:child", {}, ()),)),
        Element("y:item", {}, ()),
    ]


@pytest.mark.parametrize(
    ("path", "ids"),
    [
        # The default namespace, undeclared by xmlns='' on one element only
        (("{urn:d}r", "{urn:d}item"), ["1", "7"]),
        (("{urn:d}r", "{}item"), ["6"]),
        # A prefix bound again on one element, for its descendants too, then restored
        (("{urn:d}r", "{urn:a}item"), ["2", "5"]),
        (("{urn:d}r", "{urn:b}item"), ["3"]),
        (("{urn:d}r", "{urn:b}item", "{urn:b}item"), ["4"]),
        (("{urn:d}r", "{*}item"), ["1", "2", "3", "5", "6", "7"]),
        # Each segment is matched on its own terms, wherever it is
        (("r", "{urn:b}item", "p:item"), ["4"]),
        (("*", "{urn:b}item", "*"), ["4"]),
        (("{*}r", "p:item"), ["2", "3", "5"]),
        # The default namespace is not "no namespace"
        (("{}r", "{*}item"), []),
    ],
)
@testing.effect
def test_matches_in_scope_however_the_input_is_split(path: tuple[str, ...], ids: list[str]) -> Any:
    for chunks in _splits(SCOPES):
        found = yield from _collect(chunks, list(path), namespaces="strict")
        assert [element.attributes["id"] for element in found] == ids, chunks


@testing.effect
def test_attributes_stay_as_written_and_do_not_take_part_in_matching() -> Any:
    [first, _] = yield from _strict(SCOPES, "{urn:d}r", "{urn:d}item")
    assert _written([first]) == [Element("item", {"id": "1", "xmlns:q": "urn:q", "q:id": "0"}, ())]
    assert (yield from _strict(SCOPES, "{urn:d}r", "{urn:q}item")) == []


@testing.effect
def test_matches_the_xml_prefix_and_names_beyond_ascii() -> Any:
    xml_namespace = "{http://www.w3.org/XML/1998/namespace}"
    found = yield from _strict("<r><xml:a/></r>", "r", f"{xml_namespace}a")
    assert _written(found) == [Element("xml:a", {}, ())]
    document = "<é:😀 xmlns:é='urn:日本😀'/>"
    for chunks in _splits(document):
        found = yield from _collect(chunks, ["{urn:日本😀}😀"], namespaces="strict")
        assert [element.name for element in found] == ["é:😀"]


NOT_A_NAME = "it is not an XML name"
NO_OPENING = 'a "}" needs a namespace that starts with "{"'
SPACE_BEFORE = 'there is whitespace before the "{"'
BRACES = "braces are only allowed in a namespace at the start"
NO_CLOSING = 'the namespace has no closing "}"'
NO_LOCAL_NAME = 'there is no local name after the last "}"'
WILDCARD = 'the local name cannot be "*"'
COLON = 'the local name cannot contain ":"'
BAD_LOCAL_NAME = "the local name is not an XML name"


@pytest.mark.parametrize(
    ("segment", "reason"),
    [
        ("", "it is empty"),
        ("a b", NOT_A_NAME),
        ("**", NOT_A_NAME),
        ("a}b", NO_OPENING),
        ("}", NO_OPENING),
        ("urn:a}b", NO_OPENING),
        ("}}", NO_OPENING),
        ("a}", NO_OPENING),
        ("}a", NO_OPENING),
        ("*}a", NO_OPENING),
        ("a}b}c", NO_OPENING),
        # With no "{", whitespace is not why the "}" is invalid
        (" }", NO_OPENING),
        (" a}b", NO_OPENING),
        ("\u00a0a}b", NO_OPENING),
        ("a} b", NO_OPENING),
        ("a}b ", NO_OPENING),
        (" {urn:a}b", SPACE_BEFORE),
        ("  {urn:a}b", SPACE_BEFORE),
        ("\t{urn:a}b", SPACE_BEFORE),
        ("\r\n{urn:a}b", SPACE_BEFORE),
        ("\u00a0{urn:a}b", SPACE_BEFORE),
        ("\u3000{urn:a}b", SPACE_BEFORE),
        ("\ufeff{urn:a}b", SPACE_BEFORE),
        (" \ufeff{urn:a}b", SPACE_BEFORE),
        (" {}b", SPACE_BEFORE),
        (" {*}b", SPACE_BEFORE),
        # The whitespace is a problem even when it is not the only one
        (" {}", SPACE_BEFORE),
        (" {urn:a}*", SPACE_BEFORE),
        (" {urn:a}b:c", SPACE_BEFORE),
        (" {urn:a}b ", SPACE_BEFORE),
        (" {a}{b}c", SPACE_BEFORE),
        (" {a}b{c", SPACE_BEFORE),
        ("a{b}c", BRACES),
        ("a{b}", BRACES),
        ("a{}b", BRACES),
        ("urn:a{b}c", BRACES),
        ("x{urn:a}b", BRACES),
        ("*{urn:a}b", BRACES),
        ("a {b}c", BRACES),
        (" a{b}c", BRACES),
        ("a{b}c ", BRACES),
        ("a{b}{c}d", BRACES),
        ("a{b}c{d}e", BRACES),
        ("a{{b}}c", BRACES),
        ("a{b}c}", BRACES),
        ("}{", BRACES),
        ("a}b{c", BRACES),
        ("}a{b}", BRACES),
        ("}{urn:a}b", BRACES),
        (" }{a}b", BRACES),
        # Not whitespace in JavaScript, though the first three are in Python
        ("\x1c{urn:a}b", BRACES),
        ("\x85{urn:a}b", BRACES),
        (" \x85{urn:a}b", BRACES),
        ("\u200b{urn:a}b", BRACES),
        ("\x00{urn:a}b", BRACES),
        # With no "}" there is no namespace to name
        ("a{b", NOT_A_NAME),
        (" {urn:a", NOT_A_NAME),
        (" {", NOT_A_NAME),
        (" a", NOT_A_NAME),
        ("{urn:a", NO_CLOSING),
        ("{", NO_CLOSING),
        ("{}", NO_LOCAL_NAME),
        ("{*}", NO_LOCAL_NAME),
        ("{urn:a}", NO_LOCAL_NAME),
        ("{urn:a}b}", NO_LOCAL_NAME),
        ("{*}*", WILDCARD),
        ("{}*", WILDCARD),
        ("{urn:a}*", WILDCARD),
        ("{urn:a}b:c", COLON),
        ("{*}b:c", COLON),
        ("{}b:c", COLON),
        ("{urn:a}:b", COLON),
        ("{urn:a}b:", COLON),
        ("{urn:a}1b", BAD_LOCAL_NAME),
        ("{urn:a} b", BAD_LOCAL_NAME),
        ("{urn:a}b ", BAD_LOCAL_NAME),
        ("{urn:a}{b", BAD_LOCAL_NAME),
        ("{urn:a}\ud800", BAD_LOCAL_NAME),
    ],
)
def test_rejects_a_segment_that_is_no_name_and_says_why(segment: str, reason: str) -> None:
    # As JSON.stringify, which escapes a lone surrogate but not other text beyond ASCII
    shown = json.dumps(segment, ensure_ascii="\ud800" in segment)
    message = f"Xml: invalid element name in path: {shown} ({reason})"
    for path in ([segment], ["a", segment], ["{urn:a}b", segment]):
        with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
            xml.elements(path)


# What each reason tells the reader to do
REPAIRS: dict[str, Callable[[str], str]] = {
    NO_OPENING: lambda text: "{" + text,
    SPACE_BEFORE: lambda text: text.lstrip(" \r\n\u00a0\ufeff"),
    BRACES: lambda text: text[text.index("{") :],
    COLON: lambda text: text[: text.rindex("}") + 1] + text[text.rindex(":") + 1 :],
}
# Each makes a valid name invalid in one way
BREAKS: dict[str, Callable[[str], str]] = {
    "the { is missing": lambda name: name[1:],
    "a space before it": lambda name: " " + name,
    "a line break before it": lambda name: "\r\n" + name,
    "a no-break space before it": lambda name: "\u00a0" + name,
    "a name before it": lambda name: "a" + name,
    "a name and a space before it": lambda name: "a " + name,
    "a byte order mark before it": lambda name: "\ufeff" + name,
    "a control character before it": lambda name: "\x85" + name,
    "a } before it": lambda name: "}" + name,
    "a prefix on the local name": lambda name: name[:-1] + "p:" + name[-1],
}


@pytest.mark.parametrize("name", ["{urn:a}b", "{}b", "{*}b", "{urn:a b}b"])
@pytest.mark.parametrize("broken", BREAKS)
def test_doing_what_the_reason_says_gives_back_the_name(broken: str, name: str) -> None:
    # " {urn:a}b" was told to add a "{", which makes a different name: "{ {urn:a}b"
    xml.elements([name])
    segment = BREAKS[broken](name)
    with pytest.raises(ValueError, match="invalid element name") as raised:
        xml.elements([segment])
    [repair] = [fix for reason, fix in REPAIRS.items() if str(raised.value).endswith(f"({reason})")]
    assert repair(segment) == name


@pytest.mark.parametrize("segment", ["{{}b", "{}}b", "{{urn}}b", "{ }b", "{**}b", "{a b}b"])
def test_accepts_any_text_as_a_namespace(segment: str) -> None:
    # As in Effect, only the local name is checked
    xml.elements([segment])


def test_an_invalid_segment_is_reported_before_an_invalid_limit() -> None:
    with pytest.raises(ValueError, match="invalid element name"):
        xml.elements(["{urn:a}*"], max_element_size=0)
    with pytest.raises(ValueError, match="maxElementSize"):
        xml.elements(["{urn:a}b"], max_element_size=math.nan)


@testing.effect
def test_matches_hand_written_events_by_their_resolved_name() -> Any:
    no_namespace = StartElement("p:a", local_name="a")
    events: list[Event] = [no_namespace, EndElement("p:a")]
    [found] = yield from _from_events(events, "{*}a")
    assert (found.name, found.namespace, found.local_name) == ("p:a", None, "a")
    # A namespace of None is not "", as Effect's undefined is not
    assert (yield from _from_events(events, "{}a")) == []
    assert (yield from _from_events(events, "{urn:a}a")) == []


# --- events without resolved names ----------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [("{*}r",), ("other", "{}item"), ("{}other", "x"), ("r", "a", "{*}b"), ("*", "{urn:a}a")],
)
@testing.effect
def test_a_clark_path_needs_resolved_names_on_every_start_tag(path: tuple[str, ...]) -> Any:
    error = yield from _collect(["<r/>"], list(path)).flip()
    assert (error.kind, error.line, error.column) == ("InvalidEvent", None, None)
    assert error.message == (
        "start tag <r> without local_name for a path in Clark notation: "
        'decode with namespaces="strict"'
    )


@pytest.mark.parametrize("path", [("{}r", "a"), ("{}r", "b")], ids=["in a match", "outside one"])
@testing.effect
def test_a_later_start_tag_without_a_resolved_name_fails(path: tuple[str, ...]) -> Any:
    def start(name: str) -> StartElement:
        return StartElement(name, namespace="", local_name=name)

    events: list[Event] = [
        start("r"),
        start("b"),
        EndElement("b"),
        start("a"),
        StartElement("c"),
        EndElement("c"),
        EndElement("a"),
        EndElement("r"),
    ]
    results = yield from (
        stream.from_iterable(events, chunk_size=1)
        .pipe_through_channel(xml.elements(list(path)))
        .result()
        .run_collect()
    )
    found = [result.value for result in results if isinstance(result, Ok)]
    errors = [result.error.kind for result in results if isinstance(result, Err)]
    # What was collected before the tag is still written
    assert _written(found) == ([Element("b", {}, ())] if path[1] == "b" else [])
    assert errors == ["InvalidEvent"]


@testing.effect
def test_other_paths_do_not_need_resolved_names() -> Any:
    decodings: list[dict[str, Any]] = [{}, {"namespaces": "strict"}]
    for decoding in decodings:
        for path, names in (
            (["r", "x:item"], ["x:item"]),
            (["r", "item"], ["item"]),
            (["*", "*"], ["x:item", "y:item", "item", "other"]),
            (["item"], []),
        ):
            found = yield from _collect([DOCUMENT], path, **decoding)
            assert [element.name for element in found] == names


# --- what doesn't change ----------------------------------------------------------------


@testing.effect
def test_namespaces_and_local_names_are_not_counted_in_the_size() -> Any:
    # p:b, c, 12 and 3 are 7 code units; xmlns:p and its value are on the root
    document = "<r xmlns:p='urn:a-long-namespace'><p:b c='12'>3</p:b></r>"
    for segment in ("p:b", "{urn:a-long-namespace}b", "{*}b"):

        def collect(size: int, segment: str = segment) -> fx.Effect[list[Element], XmlError]:
            return _collect([document], ["r", segment], max_element_size=size, namespaces="strict")

        assert _written((yield from collect(7))) == [Element("p:b", {"c": "12"}, ("3",))]
        error = yield from collect(6).flip()
        assert (error.kind, error.message) == (
            "Limit",
            "element <p:b> exceeds maxElementSize of 6",
        )


@testing.effect
def test_decoding_errors_are_the_decoders_own() -> Any:
    for document, kind in (
        ("<r><p:a/></r>", "Syntax"),
        ("<!DOCTYPE r><r><p:a/></r>", "Unsupported"),
        ("<r><a:b:c/></r>", "Syntax"),
        ("<r><a p:b='1'/></r>", "Syntax"),
    ):
        for path in (("{}r", "{*}a"), ("r", "p:a")):
            error = yield from _strict(document, *path).flip()
            assert error.kind == kind, document
            assert error.line is not None


@testing.effect
def test_unbalanced_events_still_fail() -> Any:
    start = StartElement("a", namespace="", local_name="a")
    unbalanced: list[list[Event]] = [[EndElement("a")], [start], [Text("x"), start]]
    for events in unbalanced:
        error = yield from _from_events(events, "{}a").flip()
        assert error.kind == "InvalidEvent"
        assert "Clark" not in error.message


def test_a_path_is_read_when_the_channel_is_made() -> None:
    document = "<r xmlns='urn:a'><a/><b/></r>"
    path = ["{urn:a}r", "{urn:a}a"]
    channel: Any = xml.elements(path)
    path[1] = "{urn:a}b"
    program = (
        stream.make(document)
        .pipe_through_channel(xml.decode_string(namespaces="strict"))
        .pipe_through_channel(channel)
        .run_collect()
    )
    # A channel can run more than once, each time from the start
    for _ in range(2):
        assert _written(fx.run_blocking(program)) == [Element("a", {}, ())]
