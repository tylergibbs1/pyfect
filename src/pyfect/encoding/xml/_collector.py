"""``elements``: events to the trees at a path."""

from __future__ import annotations

from collections.abc import Sequence

from pyfect._js import js_length
from pyfect.encoding.xml._model import (
    Element,
    EndElement,
    Event,
    Namespaces,
    StartElement,
    Text,
    XmlError,
    invalid_event,
)
from pyfect.encoding.xml._path import ClarkName, Segment
from pyfect.encoding.xml._qnames import NO_NAMESPACES, declare


class _Open:
    __slots__ = ("_text", "children", "namespaces", "start")

    def __init__(self, start: StartElement, namespaces: Namespaces | None) -> None:
        self.start = start
        self.namespaces = namespaces
        self.children: list[Element | str] = []
        # The pieces of the text after the last child element, joined once: ``+=`` on a
        # list item copies the whole text for each piece
        self._text: list[str] = []

    def add_text(self, text: str) -> None:
        self._text.append(text)

    def add_element(self, element: Element) -> None:
        self._end_text()
        self.children.append(element)

    def element(self) -> Element:
        self._end_text()
        start, children = self.start, tuple(self.children)
        if start.local_name is None:
            return Element(start.name, start.attributes, children)
        return Element(
            start.name,
            start.attributes,
            children,
            self.namespaces,
            start.namespace,
            start.local_name,
        )

    def _end_text(self) -> None:
        if self._text:
            self.children.append("".join(self._text))
            self._text = []


class Collector:
    def __init__(self, path: Sequence[Segment], max_element_size: float) -> None:
        self.out: list[Element] = []
        self._path = path
        self._clark = any(isinstance(segment, ClarkName) for segment in path)
        self._max_element_size = max_element_size
        # The bindings in scope at each open element, from the root; also the depth
        self._scopes: list[Namespaces | None] = []
        # Number of open elements, from the root, that match the path
        self._matched = 0
        # The element being collected and its open descendants
        self._stack: list[_Open] = []
        self._size = 0

    def push(self, value: Event, /) -> None:
        if isinstance(value, StartElement):
            self._start(value)
        elif isinstance(value, EndElement):
            self._end(value)
        elif isinstance(value, Text):
            self._text(value)

    def _start(self, event: StartElement) -> None:
        if self._clark and event.local_name is None:
            raise invalid_event(
                f"start tag <{event.name}> without local_name for a path in Clark notation: "
                'decode with namespaces="strict"'
            )
        depth = len(self._scopes)
        parent = self._scopes[-1] if self._scopes else None
        collecting = bool(self._stack)
        if not collecting and (self._matched != depth or not self._path[depth].matches(event)):
            # Declarations outside the path's ancestors never reach a collected element
            self._scopes.append(parent)
            return
        strict = event.local_name is not None
        scope = declare(parent, event.attributes) if strict else parent
        self._scopes.append(scope)
        if not collecting:
            self._matched += 1
            if self._matched < len(self._path):
                return
            self._size = 0
        namespaces = (scope or NO_NAMESPACES) if strict else None
        self._stack.append(_Open(event, namespaces))
        size = js_length(event.name)
        for key, value in event.attributes.items():
            size += js_length(key) + js_length(value)
        self._grow(size)

    def _end(self, event: EndElement) -> None:
        if not self._scopes:
            raise invalid_event(f"end tag </{event.name}> without a start tag")
        if self._stack:
            element = self._stack.pop().element()
            if self._stack:
                self._stack[-1].add_element(element)
            else:
                self.out.append(element)
        if self._matched == len(self._scopes):
            self._matched -= 1
        self._scopes.pop()

    def _text(self, event: Text) -> None:
        if not self._stack or not event.text:
            return
        self._grow(js_length(event.text))
        self._stack[-1].add_text(event.text)

    def end(self) -> None:
        if self._scopes:
            raise invalid_event("events ended inside an element")

    def _grow(self, size: int) -> None:
        self._size += size
        if self._size > self._max_element_size:
            raise XmlError(
                "Limit",
                f"element <{self._stack[0].start.name}> exceeds maxElementSize of "
                f"{_limit(self._max_element_size)}",
            )


def _limit(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)
