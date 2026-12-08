"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
HTTP client and server, HttpApi and RPC.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/http/Cookies.test.ts": (
        "keeps same-name cookies with a different domain or path, in the order they were last set",
        "set, expireCookie and merge replace only the cookie with the same domain and path",
        "serializerIso round trips an ordered array of scoped cookies",
        "resolves default paths before replacing cookies in last-set order",
        "deletes every scope of a cookie cleared in one response",
    ),
    "effect/test/http/Headers.test.ts": (
        "isRedactedName matches string patterns exactly, ignoring case, and regex patterns as given",  # noqa: E501
    ),
    "effect/test/http/HttpClient.test.ts": (
        "withBaggage forwards non-empty CurrentBaggage unless the request sets baggage",
        "preserves credential and baggage headers on same-origin redirects",
        "strips credential and baggage headers on cross-origin redirects",
        "stops without sleeping when Retry-After exceeds the limit with retryOn %s",
        "compares the requested delay with a zero limit",
        "carries the request and the original store failure in a TransportError",
        "withCookiesRef stores same-name cookies set for different paths in one response",
    ),
    "effect/test/http/HttpEffect.test.ts": (
        "runs a failing pre-response handler once and sends a 500 when the %s",
        "ready and early requests wait for an asynchronous layer build",
        "a failing layer rejects ready and every request without an unhandled rejection",
    ),
    "effect/test/http/HttpMiddleware.test.ts": (
        "admits requests within the quota and rejects the rest without running the app",
        "omits time headers when the window never resets",
        "propagates store failures",
        "exposes the request baggage to the handler",
    ),
    "effect/test/http/HttpRouter.test.ts": (
        "mounts a sub-app at one of its own routes",
        "serve does not reuse an HttpRouter.layer memoized outside it",
    ),
    "effect/test/http/HttpServerResponse.test.ts": (
        "fromWeb reads the current body after the source is cloned",
        "fromWeb with raw passes the original body to toWeb",
    ),
    "effect/test/http/HttpTraceContext.test.ts": (
        "parses members leniently, skipping invalid ones",
        "encodes values and properties, skipping invalid keys",
    ),
    "effect/test/httpapi/HttpApiBuilder.test.ts": (
        "preserves omitted params for raw HttpRouter.RouteContext handlers",
        "adds Retry-After to a declared 429 from HttpMiddleware.rateLimit",
    ),
    "effect/test/httpapi/HttpApiClient.test.ts": (
        "builds a group client with the HttpClient and client middleware from the context",
        "keeps an outer endpoint's path redaction for an endpoint called from its middleware",
        "sends an optional NoContent payload only when it is supplied",
        "encodes a payload codec targeting Void using its wire schema",
        "runs checks on NoContent payloads",
        "records the declared path template only on the endpoint request",
    ),
    "effect/test/httpapi/HttpApiEndpoint.test.ts": (
        "rejects undeclared segment-leading parameters on explicit closed params",
        "validates against encoded wire keys in both codec modes",
        "validates prefixed paths across endpoint, group, and api prefixing",
        "allows omitted params, regex slashes, literal suffixes, mid-segment placeholders, and open schemas",  # noqa: E501
    ),
    "effect/test/httpapi/HttpApiSecurity.test.ts": (
        "replaces a cookie with the same name and keeps the others",
    ),
    "effect/test/rpc/RpcClient.test.ts": (
        "communicates with a plain JSON-RPC 2.0 peer over socket with strict serialization",
        "sends strict JSON-RPC notifications over HTTP",
    ),
    "effect/test/rpc/RpcServer.test.ts": (
        "reports requests rejected before dispatch to onInvalidRequest without changing the replies",  # noqa: E501
        "should skip blank ndJsonRpc stdio lines and reject values that are not JSON-RPC messages",
        "should interrupt active requests and shut down when stdin ends with onStdinEnd interrupt",
        "should shut down when stdin ends idle with onStdinEnd interrupt",
        "isolates synchronous handler and middleware throws when fatal defects are disabled",
    ),
    "platform/node/test/HttpApi.test.ts": (
        "layerClientSecurity sends credentials where the scheme declares them",
    ),
    "platform/node/test/NodeHttpClient.test.ts": ("converts response headers once",),
    "platform/node/test/NodeHttpServer.test.ts": (
        "serves a raw fromWeb body",
        "cancels a raw fromWeb body when the headers are rejected",
    ),
}
