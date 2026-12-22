"""What the text of a request hides. Spans, errors and printed requests show its URL and headers
only through a ``RequestRedaction``, so what one of them hides the others do too."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from pyfect.context import Reference
from pyfect.http import headers as _headers
from pyfect.http import url_params as _url_params
from pyfect.http._url_text import split_path
from pyfect.http.headers import Pattern

if TYPE_CHECKING:
    from pyfect._fiber import Fiber
    from pyfect.http._redacted_path import RedactedPath


@dataclass(frozen=True, slots=True)
class ClientPath:
    """The path of the request an ``HttpApi`` client sends, as sent and with its redacted
    params hidden (Effect's ``http/internal/clientPath``)."""

    sent: str = field(repr=False)
    redacted: str

    def redact(self, url: str) -> str:
        """``url`` with its path in the redacted form. A path that is not the one sent (a
        middleware or redirect changed it) may hold the params anywhere: all of it is hidden."""
        origin, path, rest = split_path(url)
        if path == self.redacted:
            return url
        return origin + (self.redacted if path == self.sent else "/REDACTED") + rest


class CurrentClientPath(Reference[ClientPath | None]):
    """The path of the endpoint being called, when it has redacted params."""

    @classmethod
    def default(cls) -> ClientPath | None:
        return None


class SchemaRedactedNames(Reference[tuple[Pattern, ...]]):
    """The header names an ``HttpApi`` client hides because their schema holds a ``Redacted``.
    They only hide: a redirect to another origin, which drops the headers
    ``CurrentRedactedNames`` matches, still carries these."""

    @classmethod
    def default(cls) -> tuple[Pattern, ...]:
        return ()


@dataclass(frozen=True, slots=True)
class RequestRedaction:
    """The names of the URL parameters and headers to hide, and the path to show."""

    params: tuple[Pattern, ...]
    headers: tuple[Pattern, ...] = ()
    path: ClientPath | RedactedPath | None = None

    def url(self, url: str) -> str:
        return self.pathname(_url_params.redact_url(url, self.params))

    def pathname(self, path: str) -> str:
        return path if self.path is None else self.path.redact(path)

    def hiding(self, params: tuple[Pattern, ...]) -> RequestRedaction:
        """This redaction, hiding the parameters ``params`` too."""
        return replace(self, params=(*self.params, *params)) if params else self


DEFAULT = RequestRedaction(
    _url_params.CurrentRedactedNames.default(), _headers.CurrentRedactedNames.default()
)
"""The redaction of a fiber that sets none."""


def redaction_of(fiber: Fiber[Any, Any]) -> RequestRedaction:
    return RequestRedaction(
        fiber.get_ref(_url_params.CurrentRedactedNames),
        (*fiber.get_ref(_headers.CurrentRedactedNames), *fiber.get_ref(SchemaRedactedNames)),
        fiber.get_ref(CurrentClientPath),
    )


def current_redaction() -> RequestRedaction:
    """The running fiber's redaction, or the default."""
    from pyfect._fiber import current_fiber

    fiber = current_fiber()
    return DEFAULT if fiber is None else redaction_of(fiber)
