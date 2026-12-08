"""The namespace bindings of collected elements, and names resolved against them
(Effect's ``Xml.attribute`` and ``Xml.resolveQName``)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from pyfect._some import Option, Some
from pyfect.encoding.xml._chars import SPACE, is_name
from pyfect.encoding.xml._model import Element, Namespaces, QName
from pyfect.encoding.xml._namespaces import XML_NAMESPACE, XMLNS_NAMESPACE, qname_colon

NO_NAMESPACES = Namespaces(MappingProxyType({}))
"""The bindings of a strictly decoded element with no declarations in scope."""


def declare(parent: Namespaces | None, attributes: Mapping[str, str]) -> Namespaces | None:
    """The bindings in scope at a start tag with ``attributes``: ``parent`` itself
    when the tag declares nothing, so elements without declarations share them."""
    declarations: dict[str, str] = {}
    for name, uri in attributes.items():
        if name == "xmlns":
            prefix = ""
        elif name.startswith("xmlns:"):
            prefix = name[6:]
        else:
            continue
        # The reserved prefixes are never listed
        if prefix not in ("xml", "xmlns"):
            declarations[prefix] = uri
    if not declarations:
        return parent
    return Namespaces(MappingProxyType(declarations), parent)


def _namespaces_of(element: Element) -> Namespaces:
    if element.namespaces is None:
        raise ValueError(
            f'Xml: element <{element.name}> has no namespaces: decode with namespaces="strict"'
        )
    return element.namespaces


def _lookup(namespaces: Namespaces, prefix: str) -> str | None:
    if prefix == "xml":
        return XML_NAMESPACE
    scope: Namespaces | None = namespaces
    while scope is not None:
        found = scope.declarations.get(prefix)
        if found is not None:
            return found
        scope = scope.parent
    return None


def attribute(element: Element, namespace: str, local_name: str) -> Option[str]:
    """The value of ``element``'s attribute in ``namespace`` named ``local_name``,
    or ``None``.

    A prefixed attribute matches by the namespace URI its prefix is bound to. An
    unprefixed attribute has the namespace ``""``, whatever the default namespace.
    ``"http://www.w3.org/2000/xmlns/"`` reads the element's own declarations, with
    ``local_name`` ``"xmlns"`` for the default one.

    ``element`` must come from events decoded with ``namespaces="strict"``: one
    without ``namespaces`` raises ``ValueError``."""
    namespaces = _namespaces_of(element)
    attributes = element.attributes
    if namespace == XMLNS_NAMESPACE:
        name = local_name if local_name == "xmlns" else f"xmlns:{local_name}"
        return Some(attributes[name]) if name in attributes else None
    if namespace == "":
        # The xmlns attribute is in the xmlns namespace
        if local_name != "xmlns" and ":" not in local_name and local_name in attributes:
            return Some(attributes[local_name])
        return None
    for name, value in attributes.items():
        colon = len(name) - len(local_name) - 1
        if (
            colon > 0
            and name[colon] == ":"
            and name.endswith(local_name)
            and _lookup(namespaces, name[:colon]) == namespace
        ):
            return Some(value)
    return None


def resolve_qname(element: Element, value: str) -> Option[QName]:
    """The qualified name in ``value`` (such as ``tns:Order`` in an ``xsi:type``),
    resolved with ``element``'s bindings, or ``None`` for an invalid name or an
    undeclared prefix.

    Leading and trailing XML whitespace is ignored. An unprefixed name is in the
    default namespace, unlike an unprefixed attribute name.

    ``element`` must come from events decoded with ``namespaces="strict"``: one
    without ``namespaces`` raises ``ValueError``."""
    namespaces = _namespaces_of(element)
    name = value.strip(SPACE)
    colon = qname_colon(name) if is_name(name) else None
    if colon is None:
        return None
    if colon == -1:
        return Some(QName(_lookup(namespaces, "") or "", name))
    namespace = _lookup(namespaces, name[:colon])
    return None if namespace is None else Some(QName(namespace, name[colon + 1 :]))
