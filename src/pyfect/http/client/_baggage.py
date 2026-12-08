"""Forwarding W3C baggage (Effect's ``HttpClient.withBaggage``)."""

from __future__ import annotations

from pyfect.effect import Effect, succeed
from pyfect.http.request import HttpClientRequest
from pyfect.http.trace_context import Baggage, CurrentBaggage, baggage_to_header


def add_baggage(request: HttpClientRequest) -> Effect[HttpClientRequest]:
    """``request`` with a ``baggage`` header from ``CurrentBaggage``, unless
    it has one or the baggage is empty (Effect's ``withBaggage``)."""
    if "baggage" in request.headers:
        return succeed(request)

    def add(baggage: Baggage) -> HttpClientRequest:
        header = baggage_to_header(baggage)
        return request if header == "" else request.set_header("baggage", header)

    return CurrentBaggage().map(add)
