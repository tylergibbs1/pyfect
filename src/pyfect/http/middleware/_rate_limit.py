"""Rate limiting requests (Effect's ``HttpMiddleware.rateLimit``)."""
# pyright: reportPrivateUsage=false

from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Never, Protocol

from pyfect import _js
from pyfect._core import Effect, _WithFiber
from pyfect._fiber import Fiber
from pyfect.duration import Duration, from_input_unsafe, to_seconds
from pyfect.duration import Input as DurationInput
from pyfect.effect import fail, succeed
from pyfect.http._request_state import append_pre_response_handler_unsafe
from pyfect.http.server_error import HttpServerError
from pyfect.http.server_request import HttpServerRequest, ServerRequest
from pyfect.http.server_response import HttpServerResponse, empty
from pyfect.persistence.rate_limiter import RateLimiterError, RateLimitExceeded

if TYPE_CHECKING:
    from pyfect.persistence.rate_limiter import Algorithm, ConsumeResult, RateLimiterService

type ExceededResponse[E, R] = Callable[
    [RateLimitExceeded, ServerRequest], HttpServerResponse | Effect[HttpServerResponse, E, R]
]
"""The response to a request over the quota (or an effect making it, which may fail)."""


class RateLimitMiddleware[EM, RM](Protocol):
    """``rate_limit(...)``: wraps an app, adding ``EM`` to its errors and ``RM`` to its
    requirements."""

    def __call__[E, R](
        self, app: Effect[HttpServerResponse, E, R], /
    ) -> Effect[HttpServerResponse, E | EM, R | RM]: ...


def _too_many_requests(_exceeded: RateLimitExceeded, _request: ServerRequest) -> HttpServerResponse:
    return empty(status=429)


def rate_limit[EE = Never, RR = Never](
    *,
    limiter: RateLimiterService,
    limit: float,
    window: DurationInput,
    key: Callable[[ServerRequest], str | Effect[str, EE, RR]],
    algorithm: Algorithm = "fixed-window",
    tokens: float = 1,
    exceeded_response: ExceededResponse[EE, RR] | None = None,
) -> RateLimitMiddleware[EE | RateLimiterError, RR | HttpServerRequest]:
    """Middleware charging ``tokens`` to ``key(request)`` on ``limiter`` (``limit`` per
    ``window`` by ``algorithm``) before running the app. A request over the quota skips the
    app and gets ``exceeded_response`` (default an empty 429).

    Responses, including those rendered from errors, carry ``RateLimit-Limit``,
    ``RateLimit-Remaining`` and ``RateLimit-Reset`` (seconds, rounded up); a rejected one
    also ``Retry-After``, the wait until the request would be allowed. A window that never
    resets sends no ``RateLimit-Reset`` and leaves ``Retry-After`` as the response has it.
    With several ``rate_limit`` middlewares the headers are the rule's with the fewest
    tokens remaining.

    ``key`` is the whole store key, so prefix it per rule (``login:``): rules sharing a key
    share a counter. Store failures and ``key`` failures stay in the error channel."""
    respond = _too_many_requests if exceeded_response is None else exceeded_response
    parsed_window = from_input_unsafe(window)

    def middleware(
        app: Effect[HttpServerResponse, Any, Any],
    ) -> Effect[HttpServerResponse, Any, Any]:
        def body(fiber: Fiber[Any, Any]) -> Effect[HttpServerResponse, Any, Any]:
            request = fiber._context.get_unsafe(HttpServerRequest)

            def exceeded(error: RateLimiterError) -> Effect[HttpServerResponse, Any, Any]:
                reason = error.reason
                if not isinstance(reason, RateLimitExceeded):
                    return fail(error)
                append_pre_response_handler_unsafe(
                    fiber._context, _headers(reason.limit, 0, reason.retry_after, exceeded=True)
                )
                response = respond(reason, request)
                return succeed(response) if isinstance(response, HttpServerResponse) else response

            def admitted(result: ConsumeResult) -> Effect[HttpServerResponse, Any, Any]:
                remaining = max(0, math.floor(result.remaining))
                append_pre_response_handler_unsafe(
                    fiber._context,
                    _headers(result.limit, remaining, result.reset_after, exceeded=False),
                )
                return app

            def consume(store_key: str) -> Effect[HttpServerResponse, Any, Any]:
                return limiter.consume(
                    key=store_key,
                    limit=limit,
                    window=parsed_window,
                    algorithm=algorithm,
                    on_exceeded="fail",
                    tokens=tokens,
                ).match_effect(on_failure=exceeded, on_success=admitted)

            store_key = key(request)
            return consume(store_key) if isinstance(store_key, str) else store_key.flat_map(consume)

        return _WithFiber(body)

    return middleware


def _count(header: str) -> float:
    """A remaining count another rule wrote; not a number never wins."""
    try:
        return float(header)
    except ValueError:
        return math.nan


def _headers(
    limit: float, remaining: int, reset: Duration, *, exceeded: bool
) -> Callable[[ServerRequest, HttpServerResponse], Effect[HttpServerResponse, HttpServerError]]:
    def handler(
        _request: ServerRequest, response: HttpServerResponse
    ) -> Effect[HttpServerResponse, HttpServerError]:
        current = response.headers.get("ratelimit-remaining")
        # Another rule already reported fewer tokens left.
        if current is not None and _count(current) < remaining:
            return succeed(response)
        headers = {"ratelimit-limit": _js.js_string(limit), "ratelimit-remaining": str(remaining)}
        if not reset.is_finite():
            # Drop an earlier rule's reset; keep the app's or the custom response's Retry-After.
            return succeed(response.remove_header("ratelimit-reset").set_headers(headers))
        seconds = str(math.ceil(to_seconds(reset)))
        headers["ratelimit-reset"] = seconds
        if exceeded:
            headers["retry-after"] = seconds
        return succeed(response.set_headers(headers))

    return handler


__all__ = ["ExceededResponse", "RateLimitMiddleware", "rate_limit"]
