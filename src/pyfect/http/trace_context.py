"""Trace context headers (Effect's ``HttpTraceContext``): the W3C
``traceparent`` and Zipkin ``b3`` headers a client sends with its span, and
reading a parent span back from them; and W3C ``baggage``.

Baggage propagation is opt-in: ``middleware.baggage`` sets ``CurrentBaggage``
from a request and ``HttpClientService.with_baggage`` forwards it. Baggage is
untrusted caller input: never authorize by it."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import quote, unquote

from pyfect._js import text_encode, trim
from pyfect.context import Reference
from pyfect.http.headers import Headers
from pyfect.tracer import ExternalSpan, Span
from pyfect.tracer._spans import propagated_span

type FromHeaders = Callable[[Headers], ExternalSpan | None]


def to_headers(span: Span) -> Headers:
    """``b3`` and ``traceparent`` headers naming ``span``, or the nearest
    ancestor that propagates of a span with ``DisablePropagation``. With no such
    ancestor they hold the ids of ``span``, ``noop``, which receivers ignore."""
    propagated = propagated_span(span)
    sent = span if propagated is None else propagated
    above = None if isinstance(sent, ExternalSpan) else sent.parent
    parent = "" if above is None else f"-{above.span_id}"
    b3_flag, w3c_flags = ("1", "01") if sent.sampled else ("0", "00")
    trace_id = sent.trace_id.rjust(32, "0")
    return Headers(
        {
            "b3": f"{sent.trace_id}-{sent.span_id}-{b3_flag}{parent}",
            "traceparent": f"00-{trace_id}-{sent.span_id}-{w3c_flags}",
        }
    )


# Lowercase only, as W3C Trace Context and B3 write them.
_W3C_TRACE_ID = re.compile(r"[0-9a-f]{32}")
_W3C_SPAN_ID = re.compile(r"[0-9a-f]{16}")
_W3C_TRACE_FLAGS = re.compile(r"[0-9a-f]{2}")
_B3_TRACE_ID = re.compile(r"[0-9a-f]{16}|[0-9a-f]{32}")


def _b3_ids(trace_id: str, span_id: str) -> bool:
    return (
        _B3_TRACE_ID.fullmatch(trace_id) is not None and _W3C_SPAN_ID.fullmatch(span_id) is not None
    )


def w3c(headers: Headers) -> ExternalSpan | None:
    """The span of a version ``00`` ``traceparent`` header with lowercase
    identifiers and two-digit trace flags."""
    traceparent = headers.get("traceparent")
    if not traceparent:
        return None
    parts = traceparent.split("-")
    if len(parts) != 4:
        return None
    version, trace_id, span_id, flags = parts
    if (
        version != "00"
        or _W3C_TRACE_ID.fullmatch(trace_id) is None
        or _W3C_SPAN_ID.fullmatch(span_id) is None
        or _W3C_TRACE_FLAGS.fullmatch(flags) is None
        or trace_id == "0" * 32
        or span_id == "0" * 16
    ):
        return None
    return ExternalSpan(span_id=span_id, trace_id=trace_id, sampled=int(flags, 16) & 1 == 1)


def b3(headers: Headers) -> ExternalSpan | None:
    """The span of a single ``b3`` header."""
    value = headers.get("b3")
    if value is None:
        return None
    parts = value.split("-")
    if len(parts) < 2 or not _b3_ids(parts[0], parts[1]):
        return None
    sampled = parts[2] in ("1", "d") if len(parts) > 2 and parts[2] else True
    return ExternalSpan(span_id=parts[1], trace_id=parts[0], sampled=sampled)


def xb3(headers: Headers) -> ExternalSpan | None:
    """The span of the multi-header ``x-b3-*`` form."""
    trace_id = headers.get("x-b3-traceid")
    span_id = headers.get("x-b3-spanid")
    if not trace_id or not span_id or not _b3_ids(trace_id, span_id):
        return None
    flagged = headers.get("x-b3-sampled")
    sampled = headers.get("x-b3-flags") == "1" or (flagged in ("1", "true") if flagged else True)
    return ExternalSpan(span_id=span_id, trace_id=trace_id, sampled=sampled)


def from_headers(headers: Headers) -> ExternalSpan | None:
    """The span of ``traceparent``, else ``b3``, else ``x-b3-*``."""
    return w3c(headers) or b3(headers) or xb3(headers)


@dataclass(frozen=True, slots=True)
class BaggageEntry:
    """One W3C baggage member: its decoded ``value``, and ``properties``,
    the trimmed text after its first ``;`` (such as ``ttl=30``), if any."""

    value: str
    properties: str | None = None


type Baggage = Mapping[str, BaggageEntry]
"""Baggage entries by member name."""

_EMPTY_BAGGAGE: Baggage = MappingProxyType({})


class CurrentBaggage(Reference[Baggage]):
    """The current baggage (Effect's ``HttpTraceContext.CurrentBaggage``),
    empty by default."""

    @classmethod
    def default(cls) -> Baggage:
        return _EMPTY_BAGGAGE


# RFC 7230 token
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
# Tabs and printable ASCII except commas, which would start another member.
_PROPERTIES = re.compile(r"[\t\x20-\x2b\x2d-\x7e]+")


def _decode_value(value: str) -> str:
    # Invalid UTF-8 becomes U+FFFD and a stray ``%`` stays (``decodeURIComponent`` throws).
    return unquote(value, errors="replace")


def baggage_from_header(header: str) -> Baggage:
    """The entries of a W3C ``baggage`` header. A member without ``=`` or
    whose key is not a token is skipped; a value is split at the first
    ``=`` and percent-decoded as UTF-8; the last of a repeated key wins."""
    baggage: dict[str, BaggageEntry] = {}
    for member in header.split(","):
        pair, semicolon, rest = member.partition(";")
        key, equals, value = pair.partition("=")
        key = trim(key)
        if not equals or _TOKEN.fullmatch(key) is None:
            continue
        properties = trim(rest) if semicolon else ""
        baggage[key] = BaggageEntry(_decode_value(trim(value)), properties or None)
    return MappingProxyType(baggage)


def baggage_to_header(baggage: Baggage) -> str:
    """``baggage`` as a W3C ``baggage`` header value, ``""`` when no entry
    remains. Values are percent-encoded (a lone surrogate as U+FFFD); an
    entry whose key is not a token is skipped; properties with a ``,`` or a
    character other than a tab or printable ASCII are dropped, keeping the
    value."""
    members: list[str] = []
    for key, entry in baggage.items():
        if _TOKEN.fullmatch(key) is None:
            continue
        member = f"{key}={quote(text_encode(entry.value), safe="!'()*")}"
        if entry.properties is not None and _PROPERTIES.fullmatch(entry.properties) is not None:
            member += f";{entry.properties}"
        members.append(member)
    return ",".join(members)


__all__ = [
    "Baggage",
    "BaggageEntry",
    "CurrentBaggage",
    "FromHeaders",
    "b3",
    "baggage_from_header",
    "baggage_to_header",
    "from_headers",
    "to_headers",
    "w3c",
    "xb3",
]
