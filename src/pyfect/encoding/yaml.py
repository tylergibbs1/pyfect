"""YAML text to Python values and back (Effect's ``encoding/Yaml``, based on
the ``yaml`` 2.9.0 package).

``parse`` reads one document and ``parse_all`` a stream of them separated by
``---`` and ``...``, each with its own anchors. ``stringify`` and
``stringify_all`` print values as block-style YAML that ``parse`` reads back
as the same values. All four return a ``Result``, whose error is an
``EncodingError``.

A document: block and flow collections (with single ``key: value`` pairs in
flow sequences and flow keys without values), compact nested block sequences
(``- - value``), indentless sequence values, multiline plain and quoted
scalars, block scalars, anchors and aliases on values, and YAML 1.1 merge keys
(an unquoted ``<<`` merges a mapping or a list of mappings; explicit keys win
over merged ones, earlier sources over later ones). Mapping keys are strings,
and only spaces and tabs are white space. Unlike YAML 1.2, a multiline flow
collection's closing bracket may sit at its parent's indentation.

Plain scalars follow the YAML 1.2 core schema, case included: ``null``,
``Null``, ``NULL``, ``~`` and nothing are ``None``; ``true``, ``True`` and
``TRUE`` are booleans and ``tRuE`` is text; ``012`` is 12, ``0o14`` and ``0xC``
too, while ``1_000``, ``0XC`` and dates are text. An integer is an ``int`` and
any other number a ``float``, where Effect has JavaScript numbers. The tags
``!!str``, ``!!int``, ``!!float``, ``!!bool``, ``!!null``, ``!!seq`` and
``!!map`` are read, and content that does not match its tag fails.

Refused: other tags, directives but ``%YAML 1.2``, explicit keys (``? key``),
anchors, tags and aliases on mapping keys, recursive aliases, a block sequence
on a mapping key's line (``key: - value``), a flow key without a value that
holds a ``:`` (``{a:1}``), more than 1000 nested collections, merge keys that
copy more than 100,000 keys in one document, and integers past
``MAX_INTEGER_DIGITS``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from pyfect._binary_codecs import EncodingError
from pyfect._nesting import parse_nested
from pyfect.encoding import _yaml_print
from pyfect.encoding._yaml_block import YamlParser
from pyfect.encoding._yaml_scalar import MAX_INTEGER_DIGITS
from pyfect.result import Err, Ok, Result


def _decoded[A](text: str, read: Callable[[YamlParser], A]) -> Result[A, EncodingError]:
    try:
        return Ok(parse_nested(lambda: read(YamlParser(text))))
    except ValueError as error:
        return Err(EncodingError(kind="Decode", module="Yaml", input=text, message=str(error)))


def parse(text: str) -> Result[object, EncodingError]:
    """One YAML document as Python values, or an ``EncodingError`` saying what is wrong:
    mappings are ``dict[str, ...]``, sequences ``list``, scalars ``None``, ``bool``, ``int``,
    ``float`` or ``str``. Empty or comment-only text is ``None``. More than one document
    fails; ``parse_all`` reads a stream.

    A ``!!str`` tag reads a scalar as it is written, so ``!!str 0x10`` is ``"0x10"``, and
    ``!!int "42"`` is ``42``. Quote text that YAML reads as something else."""
    return _decoded(text, YamlParser.parse_one)


def parse_all(text: str, /) -> Result[list[object], EncodingError]:
    """Each document of a YAML stream, read as ``parse`` reads one, or an
    ``EncodingError`` for the first that cannot be read. Documents are
    separated by ``---`` and ``...`` at the start of a line; an empty document
    is ``None``, and text holding none is ``[]``. Anchors are scoped to their
    document. A ``%YAML 1.2`` line may come before a document's ``---``."""
    return _decoded(text, YamlParser.parse_all)


def _printed(value: object, print: Callable[[], str]) -> Result[str, EncodingError]:
    try:
        return Ok(print())
    except _yaml_print.PrintError as error:
        return Err(EncodingError(kind="Encode", module="Yaml", input=value, message=str(error)))


def stringify(value: object, /, *, indent: int = 2) -> Result[str, EncodingError]:
    """``value`` as one YAML document, or an ``EncodingError`` naming the path
    of what cannot be printed.

    ``None``, booleans, numbers, strings, lists, tuples and dicts with string
    keys print, collections in block style with keys in insertion order (empty
    ones as ``{}`` and ``[]``), each nested ``indent`` spaces. A string prints
    plain when ``parse`` reads it back unchanged, double-quoted otherwise, so
    ``"true"``, ``"1"``, ``"a: b"`` and the merge key ``"<<"`` stay strings; a
    fixed list of spellings YAML 1.1 parsers read as other types (any case of
    ``yes``, ``no``, ``on``, ``off``, ``y``, ``n``, numbers such as ``1_000``,
    dates such as ``2024-01-01``) and strings starting with ``---`` or ``...``
    are quoted too. Non-printable characters are escaped. A multiline string
    whose lines have no surrounding whitespace prints as a literal block
    scalar. Floats print as floats (``1.0``, not Effect's ``1``), so they
    read back as ``float``; non-finite ones as ``.inf``, ``-.inf`` and ``.nan``.

    A value whose class has ``to_json`` prints as what it gives, as
    ``JSON.stringify``'s ``toJSON``. Any other value, a cycle, nesting past
    1000 collections (counting empty ones, as ``parse`` does) and a key longer
    than 1024 characters once printed fail. Shared values print in full,
    without anchors. The output ends with a line break."""
    return _printed(
        value,
        lambda: _yaml_print.print_document(value, "value", _yaml_print.indent_step(indent)),
    )


def stringify_all(values: Iterable[object], /, *, indent: int = 2) -> Result[str, EncodingError]:
    """``values`` as a stream of YAML documents separated by ``---``, each
    printed as ``stringify`` prints it; an empty iterable is ``""``. A failure
    names its path from the document's index, such as ``value[1].id``."""
    return _printed(
        values, lambda: _yaml_print.print_stream(values, _yaml_print.indent_step(indent))
    )


__all__ = ["MAX_INTEGER_DIGITS", "parse", "parse_all", "stringify", "stringify_all"]
