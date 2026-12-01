"""The names in an ``elements`` path, parsed once into what each matches."""

from __future__ import annotations

from dataclasses import dataclass

from pyfect.encoding.xml._chars import is_name, quoted
from pyfect.encoding.xml._model import StartElement


@dataclass(frozen=True, slots=True)
class AnyName:
    """``*``."""

    def matches(self, _event: StartElement, /) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class WrittenName:
    """A name as written in the document, with its prefix."""

    name: str

    def matches(self, event: StartElement, /) -> bool:
        return self.name == event.name


@dataclass(frozen=True, slots=True)
class ClarkName:
    """``{namespace}local_name``. The namespace is ``""`` for no namespace, and
    ``None`` (``{*}``) for any namespace or none."""

    namespace: str | None
    local_name: str

    def matches(self, event: StartElement, /) -> bool:
        return self.local_name == event.local_name and (
            self.namespace is None or self.namespace == event.namespace
        )


type Segment = AnyName | WrittenName | ClarkName


def parse_segment(text: str) -> Segment:
    if text == "*":
        return AnyName()
    if is_name(text):
        return WrittenName(text)
    # The last "}" ends the namespace: a namespace can contain "}", a local name cannot
    close = text.rfind("}")
    local_name = text[close + 1 :]
    if text.startswith("{") and is_name(local_name) and ":" not in local_name:
        namespace = text[1:close]
        return ClarkName(None if namespace == "*" else namespace, local_name)
    raise ValueError(f"Xml: invalid element name in path: {quoted(text)}")
