"""Reading W3C baggage from the request (Effect's ``HttpMiddleware.baggage``)."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any

from pyfect._core import Effect, _WithFiber
from pyfect._effect_args import require_effect
from pyfect._fiber import Fiber
from pyfect._primitives import _Locally
from pyfect.http.server_request import HttpServerRequest
from pyfect.http.server_response import HttpServerResponse
from pyfect.http.trace_context import CurrentBaggage, baggage_from_header


def baggage[E, R](
    app: Effect[HttpServerResponse, E, R],
) -> Effect[HttpServerResponse, E, R | HttpServerRequest]:
    """``app`` with ``CurrentBaggage`` read from the request's ``baggage``
    header (``trace_context.baggage_from_header``); without the header the
    current baggage stays. Baggage is untrusted caller input."""
    require_effect(app, "app")

    def body(fiber: Fiber[Any, Any]) -> Effect[HttpServerResponse, E, R]:
        header = fiber._context.get_unsafe(HttpServerRequest).headers.get("baggage")
        if header is None:
            return app
        baggage = baggage_from_header(header)
        return _Locally(app, lambda ctx: ctx.add(CurrentBaggage, baggage))

    return _WithFiber(body)
