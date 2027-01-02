"""Ports of Effect's ``encoding/Xml.test.ts``.

Each test's docstring is the Effect test title. Events are frozen dataclasses
(``Effect``'s ``_tag`` is the class), ``Stream.mkString`` is ``run_string`` and
``Uint8Array`` is ``bytes``. Line, column and limit positions count UTF-16 code
units as Effect's do; ``_splits`` splits at every UTF-16 index, as ``split("")``
does, so a chunk can end in half a surrogate pair.

Adapted, with the reason:

- "does not expose inherited attribute values": a ``dict`` inherits nothing, so
  it checks that the absent keys are absent and ``__proto__`` is ordinary.
- "rejects invalid options at construction" raises ``ValueError``.
"""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import math
import pickle
from collections.abc import Iterator
from typing import Any, cast

import pytest

import pyfect as fx
from pyfect import channel, stream, testing
from pyfect.encoding import xml
from pyfect.encoding.xml import (
    Comment,
    Declaration,
    Doctype,
    Element,
    EndElement,
    Event,
    ProcessingInstruction,
    StartElement,
    Text,
    XmlError,
)
from pyfect.option import Some
from pyfect.result import Err, Ok

BOM = "﻿"


def start(name: str, attributes: dict[str, str] | None = None) -> StartElement:
    return StartElement(name, attributes or {})


end = EndElement
text = Text
comment = Comment
pi = ProcessingInstruction


def decode_string(chunks: list[str], **options: Any) -> fx.Effect[list[Event], XmlError]:
    return (
        stream.from_iterable(chunks, chunk_size=1)
        .pipe_through_channel(xml.decode_string(**options))
        .run_collect()
    )


def decode_bytes(chunks: list[bytes], **options: Any) -> fx.Effect[list[Event], XmlError]:
    return (
        stream.from_iterable(chunks, chunk_size=1)
        .pipe_through_channel(xml.decode(**options))
        .run_collect()
    )


def encode_string(events: list[Event]) -> fx.Effect[str, XmlError]:
    return stream.from_iterable(events).pipe_through_channel(xml.encode_string()).run_string()


def elements(document: str, path: list[str], **options: Any) -> fx.Effect[list[Element], XmlError]:
    return (
        stream.make(document)
        .pipe_through_channel(xml.decode_string())
        .pipe_through_channel(xml.elements(path, **options))
        .run_collect()
    )


def _strict_elements(document: str, path: list[str]) -> fx.Effect[list[Element], XmlError]:
    return (
        stream.make(document)
        .pipe_through_channel(xml.decode_string(namespaces="strict"))
        .pipe_through_channel(xml.elements(path))
        .run_collect()
    )


def failure(effect: fx.Effect[Any, XmlError]) -> Any:
    def position(error: XmlError) -> tuple[str, int | None, int | None]:
        return (error.kind, error.line, error.column)

    return effect.flip().map(position)


def _units(value: str) -> list[str]:
    """``value.split("")``: UTF-16 code units, a surrogate pair as two strings."""
    out: list[str] = []
    for char in value:
        code = ord(char)
        if code > 0xFFFF:
            code -= 0x10000
            out += [chr(0xD800 + (code >> 10)), chr(0xDC00 + (code & 0x3FF))]
        else:
            out.append(char)
    return out


def splits(value: str) -> Iterator[list[str]]:
    units = _units(value)
    yield units
    for i in range(len(units) + 1):
        yield ["".join(units[:i]), "".join(units[i:])]


def byte_splits(value: bytes) -> Iterator[list[bytes]]:
    yield [bytes((byte,)) for byte in value]
    for i in range(len(value) + 1):
        yield [value[:i], value[i:]]


def test_identifies_xml_errors() -> None:
    """identifies Xml errors"""
    assert xml.is_xml_error(XmlError("Syntax", "boom"))
    assert not xml.is_xml_error({"_tag": "XmlError"})
    assert not xml.is_xml_error(None)


@testing.effect
def test_decodes_documents_split_at_every_index_with_fresh_state_per_run() -> Any:
    """decodes documents split at every index with fresh state per run"""
    document = (
        BOM
        + """<?xml version='1.1' encoding="UTF-8" standalone="no" ?>
<!-- prolog --><?a?>
<feed xmlns:e="urn:e" lang = 'en'>😀<br />
<e:item
  x="1"></e:item><!--inner--><?pi  data ?>
</feed>
<?xml-stylesheet d?>
"""
    )
    expected: list[Event] = [
        Declaration("1.1", "UTF-8", False),
        comment(" prolog "),
        pi("a", ""),
        start("feed", {"xmlns:e": "urn:e", "lang": "en"}),
        text("😀"),
        start("br"),
        end("br"),
        text("\n"),
        start("e:item", {"x": "1"}),
        end("e:item"),
        comment("inner"),
        pi("pi", "data "),
        text("\n"),
        end("feed"),
        pi("xml-stylesheet", "d"),
    ]
    for chunks in splits(document):
        assert (yield from decode_string(chunks)) == expected
    decoder = xml.decode_string()

    def run(value: str) -> Any:
        return stream.make(value).pipe_through_channel(decoder).run_collect()

    assert (yield from run("<a/>")) == [start("a"), end("a")]
    assert (yield from run("<b/>")) == [start("b"), end("b")]


@testing.effect
def test_does_not_expose_inherited_attribute_values() -> Any:
    """does not expose inherited attribute values"""
    events = yield from decode_string(
        ["<a><b id='1'/><c __proto__='literal' constructor='own'/></a>"]
    )
    attributes = [event.attributes for event in events if isinstance(event, StartElement)]
    for absent in attributes[:2]:
        assert "constructor" not in absent
        assert "toString" not in absent
        assert "__proto__" not in absent
    assert attributes[2]["__proto__"] == "literal"
    assert attributes[2]["constructor"] == "own"


@testing.effect
def test_decodes_character_data_and_attribute_values() -> Any:
    """decodes character data and attribute values"""
    document = (
        '<a>p<b c="x\ty\r\nz&#10;&#9;&quot;]]>" __proto__=\'&apos;"\'/>'
        "&lt;&gt;&amp;&apos;&quot;&#65;&#x42;\r\n\r&#13;<![CDATA[<y>&amp;\r]]]]>\r\nz"
        "<!--c--><![CDATA[]]></a>"
    )
    for chunks in splits(document):
        assert (yield from decode_string(chunks)) == [
            start("a"),
            text("p"),
            start("b", {"c": 'x y z\n\t"]]>', "__proto__": "'\""}),
            end("b"),
            text("<>&'\"AB\n\n\r<y>&amp;\n]]\nz"),
            comment("c"),
            end("a"),
        ]


@testing.effect
def test_decodes_doctypes_without_expanding_entities() -> Any:
    """decodes DOCTYPEs without expanding entities"""
    doctype = """<!DOCTYPE a PUBLIC " -//A//B  C " "a[1]>.dtd" [
<!ELEMENT a (#PCDATA|b)*><!ATTLIST a b CDATA 'x' c (y|z) #IMPLIED><!NOTATION n PUBLIC 'n'>
<!ENTITY e "]>"><!ENTITY f SYSTEM "file:///etc/passwd"><!ENTITY g "&e;&f;">
<!ENTITY % p '<!ENTITY q "">'>%p;<!-- ]> --><?p ]>?>]>"""
    for chunks in splits(doctype + "<a/>"):
        assert (yield from decode_string(chunks)) == [
            Doctype("a", "-//A//B C", "a[1]>.dtd"),
            start("a"),
            end("a"),
        ]
    assert (yield from failure(decode_string([doctype + "\n<a>&g;</a>"]))) == ("Unsupported", 5, 4)
    assert (yield from decode_string(["<!DOCTYPE r SYSTEM 'r.dtd'><r/>"])) == [
        Doctype("r", None, "r.dtd"),
        start("r"),
        end("r"),
    ]
    for chunks in splits("<!DOCTYPE a [text]><a/>"):
        assert (yield from decode_string(chunks)) == [Doctype("a"), start("a"), end("a")]
    for chunks in splits("<!DOCTYPE a [>]><a/>"):
        assert (yield from failure(decode_string(chunks))) == ("Syntax", 1, 14)


@testing.effect
def test_decodes_utf_8_bytes() -> Any:
    """decodes UTF-8 bytes"""
    encoded = (BOM + '<名前 é="日本">😀 &#x1F600;</名前>').encode()
    for chunks in byte_splits(encoded):
        assert (yield from decode_bytes(chunks)) == [
            start("名前", {"é": "日本"}),
            text("😀 😀"),
            end("名前"),
        ]
    invalid: list[tuple[bytes, int, int]] = [
        (b"\xfe", 1, 1),
        (b"\xff", 1, 1),
        (b"\xfe\x00", 1, 1),
        (b"\xff\x00", 1, 1),
        (b"<1\xff></a>", 1, 2),
        (b"<1\xe2", 1, 2),
        ("<a>\né".encode() + b"\xff</a>", 2, 2),
        (b"<a>\xed\xa0\x80</a>", 1, 4),
        ("<a/>€".encode()[:-1], 1, 5),
        ("<a>é日本￾</a>".encode(), 1, 7),
        ("<a>😀\x01</a>".encode(), 1, 6),
    ]
    for value, line, column in invalid:
        for chunks in byte_splits(value):
            assert (yield from failure(decode_bytes(chunks))) == ("Syntax", line, column), chunks
    latin1 = '<?xml version="1.0" encoding="ISO-8859-1"?><a/>'
    assert (yield from failure(decode_bytes([latin1.encode()]))) == ("Unsupported", 1, 1)
    assert (yield from decode_string([latin1]))[0] == Declaration("1.0", "ISO-8859-1")


@testing.effect
def test_distinguishes_contradictory_and_unsupported_encoding_declarations() -> Any:
    """distinguishes contradictory and unsupported encoding declarations"""
    cases = [
        ("", "UTF-16", "Syntax"),
        ("", "utf-32le", "Syntax"),
        ("", "ISO-10646-UCS-2", "Syntax"),
        (BOM, "ISO-8859-1", "Syntax"),
        (BOM, "US-ASCII", "Syntax"),
        (BOM, "UTF8", "Unsupported"),
        (BOM, "unicode-1-1-utf-8", "Unsupported"),
        (BOM, "unknown", "Unsupported"),
    ]
    for prefix, encoding, kind in cases:
        document = prefix + f'<?xml version="1.0" encoding="{encoding}"?><a/>'
        for chunks in byte_splits(document.encode()):
            assert (yield from failure(decode_bytes(chunks))) == (kind, 1, 1), chunks
    events = yield from decode_string([BOM + '<?xml version="1.0" encoding="UTF-16"?><a/>'])
    assert [type(event).__name__ for event in events] == [
        "Declaration",
        "StartElement",
        "EndElement",
    ]


@testing.effect
def test_rejects_utf_16_byte_order_marks_as_unsupported_across_chunk_boundaries() -> Any:
    """rejects UTF-16 byte order marks as unsupported across chunk boundaries"""
    for value in (
        bytes((0xFF, 0xFE, 0x3C, 0, 0x61, 0, 0x2F, 0, 0x3E, 0)),
        bytes((0xFE, 0xFF, 0, 0x3C, 0, 0x61, 0, 0x2F, 0, 0x3E)),
    ):
        for chunks in byte_splits(value):
            assert (yield from failure(decode_bytes(chunks))) == ("Unsupported", 1, 1)


@testing.effect
def test_decodes_ascii_bytes_under_a_us_ascii_declaration() -> Any:
    """decodes ASCII bytes under a US-ASCII declaration"""
    value = b'<?xml version="1.0" encoding="US-ASCII"?><a>ASCII &#233;</a>'
    for chunks in [[value], *byte_splits(value)]:
        assert (yield from decode_bytes(chunks)) == [
            Declaration("1.0", "US-ASCII"),
            start("a"),
            text("ASCII é"),
            end("a"),
        ]


@pytest.mark.parametrize("chunked", [False, True])
@testing.effect
def test_rejects_non_ascii_bytes_under_a_us_ascii_declaration(chunked: bool) -> Any:
    """rejects non-ASCII bytes under a US-ASCII declaration (whole)
    rejects non-ASCII bytes under a US-ASCII declaration (chunked)"""
    value = '<?xml version="1.0" encoding="US-ASCII"?><a>é</a>'.encode()
    for chunks in byte_splits(value) if chunked else [[value]]:
        assert (yield from decode_bytes(chunks).flip()).kind == "Syntax"


@testing.effect
def test_reports_start_element_positions_when_enabled() -> Any:
    """reports start element positions when enabled"""
    # Positions match XmlError: the start tag's "<", one-based UTF-16 columns, LF,
    # CR and CRLF line endings, and a leading BOM excluded
    document = BOM + "<a>\r\n <b x='1'/>\r😀<c>\n\t<d/></c></a>"
    expected: list[Event] = [
        StartElement("a", {}, 1, 1),
        text("\n "),
        StartElement("b", {"x": "1"}, 2, 2),
        end("b"),
        text("\n😀"),
        StartElement("c", {}, 3, 3),
        text("\n\t"),
        StartElement("d", {}, 4, 2),
        end("d"),
        end("c"),
        end("a"),
    ]
    for chunks in splits(document):
        assert (yield from decode_string(chunks, positions=True)) == expected, chunks
    for chunks in byte_splits(document.encode()):
        assert (yield from decode_bytes(chunks, positions=True)) == expected, chunks


@testing.effect
def test_fails_on_malformed_documents_with_positions() -> Any:
    """fails on malformed documents with positions"""
    cases = [
        ("", "Syntax", 1, 1),
        ("<a>", "Syntax", 1, 4),
        ("<a>\n<b>\r\n\r\r</c>", "Syntax", 5, 1),
        ("<a/><b/>", "Syntax", 1, 5),
        ("<a b='1' b='2'/>", "Syntax", 1, 10),
        ("<1a/>", "Syntax", 1, 2),
        ("<a>]]></a>", "Syntax", 1, 4),
        ("<a>&#xD800;</a>", "Syntax", 1, 4),
        ("<a>&unknown;</a>", "Syntax", 1, 4),
        ("<a><!-- a -- b --></a>", "Syntax", 1, 11),
    ]
    for document, kind, line, column in cases:
        for chunks in splits(document):
            assert (yield from failure(decode_string(chunks))) == (kind, line, column), chunks
    for chunks in splits("<a><b/>text</c>"):
        results = yield from (
            stream.from_iterable(chunks, chunk_size=1)
            .pipe_through_channel(xml.decode_string())
            .result()
            .run_collect()
        )
        assert [
            type(result.value).__name__ if isinstance(result, Ok) else result.error.kind
            for result in results
            if isinstance(result, Ok | Err)
        ] == ["StartElement", "StartElement", "EndElement", "Syntax"]


@testing.effect
def test_limits_token_size_and_nesting_depth() -> Any:
    """limits token size and nesting depth"""
    limits = [
        ("<a>", "0123456789", "</a>"),
        ("<a>", "<![CDATA[0123456789]]>", "</a>"),
        ("", "<a b='0123456789'/>", ""),
        ("", "<!--0123456789-->", "<a/>"),
        ("", "<?pi 0123456789?>", "<a/>"),
        ("", "<!DOCTYPE a [<!ENTITY e 'x'>]>", "<a/>"),
    ]
    for before, token, after in limits:
        for chunks in splits(before + token + after):
            assert len((yield from decode_string(chunks, max_token_size=len(token)))) > 0
            assert (yield from failure(decode_string(chunks, max_token_size=len(token) - 1))) == (
                "Limit",
                1,
                len(before) + 1,
            )
    nested = "<a><a><a/></a></a>"
    assert len((yield from decode_string([nested], max_depth=3))) == 6
    assert (yield from failure(decode_string([nested], max_depth=2))) == ("Limit", 1, 7)


@testing.effect
def test_bounds_aggregate_open_names_and_releases_them_on_close() -> Any:
    """bounds aggregate open names and releases them on close"""
    document = "<aaaa><bbbb><cccc></cccc><dddd></dddd></bbbb><eeee></eeee></aaaa>"
    for chunks in splits(document):
        assert len((yield from decode_string(chunks, max_token_size=12))) == 10
    oversized = "<aaaa><bbbb><cccc><dddd></dddd></cccc></bbbb></aaaa>"
    for chunks in splits(oversized):
        assert (yield from decode_string(chunks, max_token_size=12).flip()).kind == "Limit"


def test_rejects_invalid_options_at_construction() -> None:
    """rejects invalid options at construction"""
    for value in (0, math.nan):
        with pytest.raises(ValueError):
            xml.decode_string(max_token_size=value)
        with pytest.raises(ValueError):
            xml.decode(max_depth=value)
        with pytest.raises(ValueError):
            xml.elements(["a"], max_element_size=value)
    with pytest.raises(ValueError):
        xml.elements([])
    with pytest.raises(ValueError):
        xml.elements(["a b"])
    with pytest.raises(ValueError):
        xml.decode_string(namespaces=cast("Any", "lenient"))


# --- namespaces ------------------------------------------------------------------------


def _names(events: list[Event]) -> list[tuple[str | None, ...]]:
    return [
        (type(event).__name__, event.name, event.namespace, event.local_name)
        if isinstance(event, StartElement | EndElement)
        else (type(event).__name__,)
        for event in events
    ]


@testing.effect
def test_resolves_element_names_in_nested_scopes() -> Any:
    """resolves element names in nested scopes"""
    document = (
        '<r xmlns:p="urn:a" xmlns="urn:d"><p:s xmlns:p="urn:b" a="1" p:a="2">'
        '<u xmlns="" xml:lang="en"/><v/></p:s><p:s/></r>'
    )
    expected = [
        ("StartElement", "r", "urn:d", "r"),
        ("StartElement", "p:s", "urn:b", "s"),
        ("StartElement", "u", "", "u"),
        ("EndElement", "u", "", "u"),
        ("StartElement", "v", "urn:d", "v"),
        ("EndElement", "v", "urn:d", "v"),
        ("EndElement", "p:s", "urn:b", "s"),
        ("StartElement", "p:s", "urn:a", "s"),
        ("EndElement", "p:s", "urn:a", "s"),
        ("EndElement", "r", "urn:d", "r"),
    ]
    for chunks in splits(document):
        assert _names((yield from decode_string(chunks, namespaces="strict"))) == expected
    # Attributes stay keyed as written, including declarations
    [root, *_] = yield from decode_string([document], namespaces="strict", positions=True)
    assert root == StartElement(
        name="r",
        attributes={"xmlns:p": "urn:a", "xmlns": "urn:d"},
        line=1,
        column=1,
        namespace="urn:d",
        local_name="r",
    )


@testing.effect
def test_rejects_documents_that_are_not_namespace_well_formed() -> Any:
    """rejects documents that are not namespace-well-formed"""
    cases = [
        ('<a b:c="1"/>', 1),
        ('<r><a xmlns:p="urn:p"/><p:b/></r>', 24),
        ('<a:b:c xmlns:a="urn:a"/>', 1),
        ('<a xmlns:1="urn:a"/>', 1),
        # Fails as Syntax even though a DTD could declare other prefixes
        ("<!DOCTYPE a><xmlns:a/>", 13),
        ('<a xmlns:xmlns="urn:x"/>', 1),
        ('<a xmlns:b=""/>', 1),
        ('<a xmlns:xml="urn:x"/>', 1),
        ('<a xmlns="http://www.w3.org/XML/1998/namespace"/>', 1),
        ('<r xmlns:p="urn:x" xmlns:q="urn:x"><e p:a="1" q:a="2"/></r>', 36),
        ("<a><?b:c?></a>", 4),
    ]
    for document, column in cases:
        for chunks in splits(document):
            assert (yield from failure(decode_string(chunks, namespaces="strict"))) == (
                "Syntax",
                1,
                column,
            ), document
        assert len((yield from decode_string([document]))) > 0
    # Enough released declarations that the bindings are compacted while p
    # is shadowed
    released = "".join(f'<c xmlns:q{i}="urn:q"/>' for i in range(1000))
    shadowed = (
        f'<r xmlns:p="urn:x"><a xmlns:p="urn:y">{released}</a>'
        '<b xmlns:s="urn:x" p:x="1" s:x="2"/></r>'
    )
    assert (yield from failure(decode_string([shadowed], namespaces="strict"))) == (
        "Syntax",
        1,
        shadowed.rfind("<b") + 1,
    )
    # A DTD could declare the prefix with a default attribute value
    assert (
        yield from failure(decode_string(['<!DOCTYPE a><a p:x="1"/>'], namespaces="strict"))
    ) == ("Unsupported", 1, 13)


@testing.effect
def test_bounds_the_declarations_of_open_elements() -> Any:
    """bounds the declarations of open elements"""

    def tag(name: str) -> str:
        return f'<{name} xmlns:{name}="0123456789">'

    # Each tag declares 11 characters, so three open tags fit
    siblings = "<a>" + tag("p") + tag("q") + "</q>" + tag("r") + "</r>" + tag("s") + "</s></p></a>"
    nested = "<a>" + tag("p") + tag("q") + tag("r") + tag("s") + "</s></r></q></p></a>"
    for chunks in splits(siblings):
        events = yield from decode_string(chunks, namespaces="strict", max_token_size=40)
        assert len(events) > 0
    for chunks in splits(nested):
        assert (
            yield from failure(decode_string(chunks, namespaces="strict", max_token_size=40))
        ) == ("Limit", 1, 76)


@testing.effect
def test_delivers_a_complete_start_tag_before_pulling_the_next_event() -> Any:
    """delivers a complete start tag before pulling the next event"""
    pulls: list[Event] = []

    def note(event: Event) -> fx.Effect[None]:
        return fx.sync(lambda: pulls.append(event))

    output = yield from (
        stream.from_iterable(
            [start("stream", {"xmlns": "jabber:client"}), end("stream")], chunk_size=1
        )
        .tap(note)
        .pipe_through_channel(xml.encode_string())
        .take(1)
        .run_collect()
    )
    assert output == ['<stream xmlns="jabber:client">']
    assert len(pulls) == 1


@testing.effect
def test_writes_events_as_escaped_xml() -> Any:
    """writes events as escaped XML"""
    empty: list[Event] = [start("a"), start("b"), end("b"), end("a")]
    assert (yield from encode_string(empty)) == "<a><b></b></a>"
    assert (
        yield from stream.from_iterable(empty, chunk_size=1)
        .pipe_through_channel(xml.encode_string())
        .run_collect()
    ) == ["<a>", "<b>", "</b>", "</a>"]
    escaped: list[Event] = [
        start("a", {"b": "<&>\"'\t\n\r"}),
        text("<&> ]]> \"' \t\n\r"),
        end("a"),
    ]
    written = '<a b="&lt;&amp;>&quot;\'&#9;&#10;&#13;">&lt;&amp;&gt; ]]&gt; "\' \t\n&#13;</a>'
    assert (yield from encode_string(escaped)) == written
    assert (yield from decode_string([written])) == escaped
    document = (
        '<?xml version="1.0"?><!DOCTYPE feed SYSTEM "feed.dtd"><!--c-->'
        '<feed xmlns:a="urn:a" a:b=\'&lt;"\'><a:entry>x &amp; <![CDATA[<y>]]>\r\n</a:entry>'
        "<e/><?p d?></feed>"
    )
    decoded = yield from decode_string([document])
    encoded = yield from (
        stream.from_iterable(decoded).pipe_through_channel(xml.encode()).run_collect()
    )
    assert (yield from decode_bytes(encoded)) == decoded


@testing.effect
def test_fails_on_events_that_do_not_form_a_document() -> Any:
    """fails on events that do not form a document"""
    declaration = Declaration("1.0")
    doctype = Doctype("a")
    cases: list[list[Event]] = [
        [],
        [start("a")],
        [start("a"), end("b")],
        [end("a")],
        [start("a"), end("a"), start("b"), end("b")],
        [start("a"), end("a"), text("x")],
        [start("1a"), end("1a")],
        [start("a", {"b c": ""}), end("a")],
        [start("a"), text("\0"), end("a")],
        [start("a", {"b": "￿"}), end("a")],
        [start("a"), comment("a--b"), end("a")],
        [start("a"), comment("a-"), end("a")],
        [start("a"), pi("xml", "x"), end("a")],
        [start("a"), pi("p", "?>"), end("a")],
        [start("a"), pi("p q", ""), end("a")],
        [comment(""), declaration, start("a"), end("a")],
        [Declaration("2.0"), start("a"), end("a")],
        [Declaration("1.0", 'UTF-8"'), start("a"), end("a")],
        [start("a"), end("a"), doctype],
        [doctype, doctype, start("a"), end("a")],
        [Doctype("a ["), start("a"), end("a")],
        [Doctype("a", "p"), start("a"), end("a")],
        [Doctype("a", '"', "s"), start("a"), end("a")],
        [Doctype("a", None, "'\""), start("a"), end("a")],
    ]
    for events in cases:
        error = yield from encode_string(events).flip()
        assert error.kind == "InvalidEvent", events
        assert (error.line, error.column) == (None, None)
    for encoding in ("ISO-8859-1", "US-ASCII"):
        declared: list[Event] = [Declaration("1.0", encoding), start("a"), end("a")]
        events = stream.from_iterable(declared)
        assert (yield from events.pipe_through_channel(xml.encode_string()).run_string()) == (
            f'<?xml version="1.0" encoding="{encoding}"?><a></a>'
        )
        error = yield from events.pipe_through_channel(xml.encode()).run_drain().flip()
        assert error.kind == "InvalidEvent", encoding
    invalid: list[Event] = [start("a"), text("x"), end("b")]
    results = yield from (
        stream.from_iterable(invalid)
        .pipe_through_channel(xml.encode_string())
        .result()
        .run_collect()
    )
    assert [
        result.value if isinstance(result, Ok) else result.error.kind
        for result in results
        if isinstance(result, Ok | Err)
    ] == ["<a>x", "InvalidEvent"]


@testing.effect
def test_collects_the_elements_at_a_path() -> Any:
    """collects the elements at a path"""
    document = "<a><item id='1'><item id='2'>x</item></item><b><item/></b> <item id='3'/></a>"
    assert (yield from elements(document, ["a", "item"])) == [
        Element("item", {"id": "1"}, (Element("item", {"id": "2"}, ("x",)),)),
        Element("item", {"id": "3"}, ()),
    ]
    found = yield from elements(document, ["a", "*", "item"])
    assert [element.attributes for element in found] == [{"id": "2"}, {}]


@testing.effect
def test_matches_namespaces_in_clark_notation() -> Any:
    """matches namespaces in Clark notation"""
    document = (
        "<r xmlns:x='urn:a}b' xmlns:y='urn:a}b'>"
        "<x:item><y:child/></x:item><y:item/><item/><other/></r>"
    )
    for segment, names in {
        "{*}item": ["x:item", "y:item", "item"],
        "{}item": ["item"],
        "x:item": ["x:item"],
    }.items():
        found = yield from _strict_elements(document, ["r", segment])
        assert [item.name for item in found] == names
    scope = xml.Namespaces({"x": "urn:a}b", "y": "urn:a}b"})
    child = Element("y:child", {}, (), scope, "urn:a}b", "child")
    assert (yield from _strict_elements(document, ["r", "{urn:a}b}item"])) == [
        Element("x:item", {}, (child,), scope, "urn:a}b", "item"),
        Element("y:item", {}, (), scope, "urn:a}b", "item"),
    ]
    error = yield from elements("<r/>", ["other", "{}item"]).flip()
    assert error.kind == "InvalidEvent"


@testing.effect
def test_resolves_names_against_the_namespaces_in_scope() -> Any:
    """resolves names against the namespaces in scope"""
    xsi = "http://www.w3.org/2001/XMLSchema-instance"
    document = (
        f'<r xmlns:i="{xsi}" xmlns:t="urn:t">'
        '<a xmlns="urn:d" i:type="t:Order" xml:lang="en" n="1">'
        '<c xmlns="" xmlns:t="urn:u"/><b/></a></r>'
    )
    [a] = yield from _strict_elements(document, ["r", "a"])
    c, b = cast("tuple[Element, Element]", a.children)
    # Inherit bindings from outside the collected tree
    assert xml.resolve_qname(b, " t:Item\n") == Some(xml.QName("urn:t", "Item"))
    assert xml.resolve_qname(b, "Item") == Some(xml.QName("urn:d", "Item"))
    assert xml.resolve_qname(c, "t:Item") == Some(xml.QName("urn:u", "Item"))
    assert xml.resolve_qname(c, "Item") == Some(xml.QName("", "Item"))
    assert xml.resolve_qname(b, "p:Item") is None
    # Match attributes by namespace URI
    assert xml.attribute(a, xsi, "type") == Some("t:Order")
    assert xml.attribute(a, "http://www.w3.org/XML/1998/namespace", "lang") == Some("en")
    assert xml.attribute(a, "", "n") == Some("1")
    assert xml.attribute(a, "urn:d", "n") is None
    # Read only element-local declarations in the xmlns namespace
    xmlns = "http://www.w3.org/2000/xmlns/"
    assert xml.attribute(a, xmlns, "xmlns") == Some("urn:d")
    assert xml.attribute(c, xmlns, "t") == Some("urn:u")
    assert xml.attribute(a, xmlns, "t") is None
    plain = Element("a", {"n": "1"}, ())
    with pytest.raises(ValueError, match="no namespaces"):
        xml.attribute(plain, "", "n")
    with pytest.raises(ValueError, match="no namespaces"):
        xml.resolve_qname(plain, "a")


def test_namespaces_count_in_equality_and_repr_and_survive_pickling() -> None:
    """(pyfect) the fields of a strictly decoded ``Element`` are compared, shown and
    pickled, and one that 0.7.x pickled without them still loads."""
    scope = xml.Namespaces({"t": "urn:t"})
    element = Element("t:a", {}, (), scope, "urn:t", "a")
    assert element != Element("t:a", {}, ())
    assert hash(element) == hash(Element("t:a", {}, (), scope, "urn:t", "a"))
    assert repr(element).endswith("namespace='urn:t', local_name='a')")
    assert repr(Element("a")) == "Element(name='a', attributes={}, children=())"
    assert pickle.loads(pickle.dumps(element)) == element
    states: list[tuple[object, ...]] = [("a", {}, ()), ("a", {}, (), None)]
    for state in states:
        old = Element.__new__(Element)
        old.__setstate__(state)
        assert old == Element("a", {}, ())


@testing.effect
def test_fails_on_oversized_elements_and_unbalanced_events() -> Any:
    """fails on oversized elements and unbalanced events"""
    document = "<a>" + "<b c='12'><d>3</d></b>" * 2 + "</a>"
    assert len((yield from elements(document, ["a", "b"], max_element_size=6))) == 2
    error = yield from elements(document, ["a", "b"], max_element_size=5).flip()
    assert error.kind == "Limit"
    cases: list[list[Event]] = [[end("a")], [start("a")]]
    for events in cases:
        error = yield from (
            stream.from_iterable(events)
            .pipe_through_channel(xml.elements(["a"]))
            .run_drain()
            .flip()
        )
        assert error.kind == "InvalidEvent"
        assert (error.line, error.column) == (None, None)


# --- toEvents --------------------------------------------------------------------------


def test_preserves_child_order_attributes_and_empty_text_nodes() -> None:
    """preserves child order, attributes and empty text nodes"""
    element = Element("a", {"x": "1"}, ("", "t", "u", Element("b", {}, ()), "v"))
    assert xml.to_events(element) == (
        start("a", {"x": "1"}),
        text(""),
        text("t"),
        text("u"),
        start("b"),
        end("b"),
        text("v"),
        end("a"),
    )


@testing.effect
def test_keeps_the_namespaces_of_strictly_decoded_trees() -> Any:
    """keeps the namespaces of strictly decoded trees"""
    [tree] = yield from _strict_elements("<p:r xmlns:p='urn:p'><c/></p:r>", ["{urn:p}r"])
    events = xml.to_events(tree)
    assert events == (
        StartElement("p:r", {"xmlns:p": "urn:p"}, namespace="urn:p", local_name="r"),
        StartElement("c", {}, namespace="", local_name="c"),
        EndElement("c", "", "c"),
        EndElement("p:r", "urn:p", "r"),
    )
    collected = yield from (
        stream.from_iterable(events)
        .pipe_through_channel(xml.elements(["{urn:p}r", "{}c"]))
        .run_collect()
    )
    assert collected == [Element("c", {}, (), tree.namespaces, "", "c")]


def test_converts_deep_trees_without_overflowing_the_stack() -> None:
    """converts deep trees without overflowing the stack"""
    element = Element("a", {}, ())
    for _ in range(100_000):
        element = Element("a", {}, (element,))
    assert len(xml.to_events(element)) == 200_002


@testing.effect
def test_propagate_upstream_errors_and_done_values() -> Any:
    """propagate upstream errors and done values"""
    error = yield from (
        stream.make("<a><b>")
        .concat(stream.fail("upstream"))
        .pipe_through_channel(xml.decode_string())
        .run_drain()
        .flip()
    )
    assert error == "upstream"

    def events() -> Any:
        yield from [start("a"), end("a")]
        return "done"

    source: Any = channel.from_iterator_array(events)
    assert (yield from source.pipe_to(xml.encode()).run_drain()) == "done"


@testing.effect
def test_emit_elements_before_pulling_the_rest_of_the_input() -> Any:
    """emit elements before pulling the rest of the input"""
    pulls: list[str] = []

    def note(chunk: str) -> fx.Effect[None]:
        return fx.sync(lambda: pulls.append(chunk))

    item = yield from (
        stream.from_iterable(["<a>", "<item/>", "<item/>", "</a>"], chunk_size=1)
        .tap(note)
        .pipe_through_channel(xml.decode_string())
        .pipe_through_channel(xml.elements(["a", "item"]))
        .take(1)
        .run_collect()
    )
    assert item == [Element("item", {}, ())]
    assert len(pulls) == 2
