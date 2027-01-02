"""Ports of Effect's ``http/HttpRouter.test.ts``, plus the router cases of
``HttpEffect.test.ts`` and ``HttpDecompression.test.ts``.

Each test's docstring is the Effect test title. Web handlers are
``web_handler`` asyncio handlers, and ``dispose`` returns the shared
future Effect's returns the shared promise of.
"""

import asyncio
import gzip
from collections.abc import Callable
from typing import Any, Literal, Never

import pytest

import pyfect as fx
from pyfect import effect, layer, testing
from pyfect.context import Context
from pyfect.exit import Failure
from pyfect.http import find_my_way, router, server, server_response
from pyfect.http.http_effect import append_pre_response_handler
from pyfect.http.middleware import decompression
from pyfect.http.router import HttpRouter, HttpRouterService, RouterConfig
from pyfect.http.server import HttpServer
from pyfect.http.server_error import HttpServerError, RouteNotFound, cause_response
from pyfect.http.server_request import HttpServerRequest, ServerRequest
from pyfect.http.server_response import HttpServerResponse
from pyfect.http.url_params import CurrentRedactedNames
from pyfect.http.web import WebRequest
from pyfect.http.web_handler import request_from_web
from pyfect.logger import CurrentLogAnnotations, CurrentLoggers, Logger
from pyfect.net.net_address import inet_address_unsafe, ipv4_loopback
from pyfect.scope import Scope, add_finalizer, scoped
from pyfect.tracer import CurrentTracer, NativeSpan, SpanRequest, Tracer

BIG_JSON = '{"text":"' + "All work and no play makes Jack a dull boy. " * 100 + '"}'


def _echo_url(request: ServerRequest) -> fx.Effect[HttpServerResponse]:
    return effect.succeed(server_response.text(request.url))


def _layer_prefixed(prefix: str) -> fx.Layer[HttpRouter, Never, HttpRouter]:
    return layer.effect(HttpRouter, HttpRouter().map(lambda service: service.prefixed(prefix)))


def _fetch_text(
    app: fx.Layer[Any, Any, Any],
    path: str,
    router_config: find_my_way.RouterConfig | None = None,
) -> str:
    async def main() -> str:
        made = router.to_web_handler(app, disable_logger=True, router_config=router_config)
        try:
            response = await made.handler(WebRequest(f"http://localhost{path}"))
            return await response.text()
        finally:
            await made.dispose()

    return asyncio.run(main())


@pytest.mark.parametrize("first", ["static", "wildcard"])
def test_dispatches_static_and_wildcard_routes_with_first_registered_first(first: str) -> None:
    """dispatches static and wildcard routes with ${first} registered first"""
    exact = router.route("GET", "/test", server_response.text("static"))
    wildcard = router.route("GET", "/test/*", server_response.text("wildcard"))

    def register(service: HttpRouterService) -> fx.Effect[None]:
        ordered = [exact, wildcard] if first == "static" else [wildcard, exact]
        return fx.for_each(ordered, lambda route: service.add_all([route]), discard=True)

    routes = router.use(register)
    assert _fetch_text(routes, "/test") == "static"
    assert _fetch_text(routes, "/test/anything") == "wildcard"


@pytest.mark.parametrize("first", ["explicit", "wildcard"])
def test_rejects_colliding_regex_patterns_with_first_registered_first(first: str) -> None:
    """rejects colliding regex patterns with ${first} registered first"""
    explicit = router.route("GET", "/files/:id(456)", server_response.empty())
    wildcard = router.route("GET", "/files/:id(123)/*", server_response.empty())
    ordered = [explicit, wildcard] if first == "explicit" else [wildcard, explicit]
    result = fx.run_sync_exit(router.make.flat_map(lambda service: service.add_all(ordered)))
    assert isinstance(result, Failure)
    assert [(type(d), str(d)) for d in result.cause.defects] == [
        (ValueError, "Method 'GET' already declared for route '/files/:()'")
    ]


def test_records_redacted_params_in_server_spans_and_logs() -> None:
    """records redacted params in server spans and logs"""
    spans: list[NativeSpan] = []

    def make_span(request: SpanRequest) -> NativeSpan:
        span = NativeSpan(request)
        spans.append(span)
        return span

    urls: list[object] = []
    recorder = Logger.make(
        lambda options: urls.append(options.fiber.get_ref(CurrentLogAnnotations).get("http.url"))
    )
    paths = [
        "/hooks/123/s3cret?key=q",
        "/assets/tok/site.css",
        "/codes/a1-7",
        "/named/12",
        "/opt",
        "/other/s3cret",
        "/vault/1/s3cret",
        "/mounted/1/s3cret",
    ]

    @fx.fn
    def program():
        inner = yield from router.to_http_effect(
            router.add("GET", "/:id/:secret", _echo_url, redacted_params=["secret"])
        )
        app = layer.merge(
            router.add("GET", "/hooks/:id/:secret", _echo_url, redacted_params=["secret"]),
            router.add("GET", "/assets/*", _echo_url, redacted_params=["*"]),
            # Nested regex capture shifts param indices, so all params are redacted.
            router.add(
                "GET", "/codes/:secret(^(a|b)\\d+)-:id", _echo_url, redacted_params=["secret"]
            ),
            router.add("GET", "/named/:id(?P<digits>\\d+)", _echo_url, redacted_params=["id"]),
            router.add("GET", "/opt/:p1-:p2?", _echo_url, redacted_params=["p2"]),
            router.add("GET", "*", _echo_url, redacted_params=["*"]),
            router.use(
                lambda service: service.prefixed("/vault").add(
                    "*", "*", inner.or_die(), redacted_params=["*"]
                )
            ),
            router.use(lambda service: service.prefixed("/mounted").add("*", "*", inner.or_die())),
        )
        context = (
            Context.make(CurrentTracer, Tracer(make_span))
            .add(CurrentLoggers, (recorder,))
            .add(CurrentRedactedNames, ("key",))
        )

        async def main() -> list[str]:
            made = router.to_web_handler(app)
            try:
                out: list[str] = []
                for path in paths:
                    response = await made.handler(WebRequest(f"http://localhost{path}"), context)
                    out.append(await response.text())
                return out
            finally:
                await made.dispose()

        return asyncio.run(main())

    bodies = fx.run_blocking(scoped(program()))
    expected_paths = [
        "/hooks/123/REDACTED",
        "/assets/REDACTED",
        "/codes/REDACTED-REDACTED",
        "/named/REDACTED",
        "/opt",
        "/REDACTED",
        "/vault/REDACTED",
        "/mounted/1/REDACTED",
    ]
    assert bodies[0] == "/hooks/123/s3cret?key=q"
    assert urls == expected_paths
    assert [span.attributes.get("url.path") for span in spans] == expected_paths
    assert spans[0].attributes["url.full"] == "http://localhost/hooks/123/REDACTED?key=REDACTED"


def test_rejects_a_string_as_redacted_params() -> None:
    """A bare string is a mistake for a list of one name, which would redact each letter."""
    with pytest.raises(TypeError, match="not the string 'secret'"):
        router.route("GET", "/:secret", server_response.empty(), redacted_params="secret")


def test_normalizes_the_prefix_stored_by_prefix_route() -> None:
    """normalizes the prefix stored by prefixRoute"""
    route = router.route("GET", "/users", server_response.text("ok")).pipe(
        router.prefix_route("/api/")
    )
    assert route.prefix == "/api"


def test_handles_prefixed_routes_with_to_web_handler() -> None:
    """handles prefixed routes with toWebHandler"""
    app = router.use(
        lambda service: service.prefixed("/api").add("GET", "/hello", server_response.text("hi"))
    )

    async def main() -> tuple[int, str]:
        made = router.to_web_handler(app)
        try:
            response = await made.handler(WebRequest("http://localhost/api/hello"))
            return response.status, await response.text()
        finally:
            await made.dispose()

    assert asyncio.run(main()) == (200, "hi")


def test_to_web_handler_shares_in_progress_disposal() -> None:
    """toWebHandler shares in-progress disposal"""

    async def main() -> bool:
        started = asyncio.Event()
        release = asyncio.Event()

        async def finalize() -> None:
            started.set()
            await release.wait()

        app = layer.effect_discard(add_finalizer(lambda _exit: effect.from_async(finalize)))
        made = router.to_web_handler(app, disable_logger=True)
        await made.handler(WebRequest("http://localhost/"))
        first = made.dispose()
        await started.wait()
        second = made.dispose()
        release.set()
        await asyncio.gather(first, second)
        return second is first

    assert asyncio.run(main())


@pytest.mark.parametrize(("prefix", "request_url"), [("/", "/users"), ("/api/", "/api/users")])
def test_preserves_the_local_url_for_the_prefix(prefix: str, request_url: str) -> None:
    """preserves the local URL for the ${prefix} prefix"""
    routes = router.use(lambda service: service.prefixed(prefix).add("GET", "/users", _echo_url))
    assert _fetch_text(routes, request_url) == "/users"


@pytest.mark.parametrize(
    ("prefix", "request_url", "expected"),
    [
        ("/tenants/:tenant", "/tenants/a/users?x=1", "/users?x=1"),
        ("/tenants/:tenant([^/]+)", "/tenants/acme/users?x=1", "/users?x=1"),
        ("/café", "/caf%C3%A9/users", "/users"),
    ],
)
def test_removes_the_matched_prefix(prefix: str, request_url: str, expected: str) -> None:
    """removes the matched ${prefix} prefix from ${requestUrl}"""
    routes = router.use(lambda service: service.prefixed(prefix).add("GET", "/users", _echo_url))
    assert _fetch_text(routes, request_url) == expected


def test_routes_a_query_only_url_to_the_root_of_a_router_mounted_under_a_prefix() -> None:
    """routes a query-only URL to the root of a router mounted under a prefix"""

    @fx.fn
    def program():
        admin = yield from router.to_http_effect(router.add("GET", "/", _echo_url))
        routes = router.use(
            lambda service: service.prefixed("/admin").add("*", "*", admin.or_die())
        )
        return _fetch_text(routes, "/admin?tab=1")

    assert fx.run_blocking(scoped(program())) == "/?tab=1"


_ADMIN = router.add("GET", "/admin/stats", server_response.text("admin stats"))


type _App = fx.Effect[HttpServerResponse, Never, router.Provided]


def _mounted(
    sub_app: fx.Layer[Never, Never, HttpRouter],
    method: Literal["*", "GET"],
    path: str,
    guard: Callable[[_App], _App],
) -> fx.Layer[Never, Never, HttpRouter]:
    """A router with ``sub_app`` at ``path``, behind ``guard``."""

    def add(service: HttpRouterService) -> fx.Effect[None, Never, Scope]:
        return router.to_http_effect(sub_app).flat_map(
            lambda admin: service.add(method, path, guard(admin.or_die()))
        )

    return router.use(add)


def _fetch_admin(app: Any, headers: dict[str, str]) -> tuple[int, str]:
    async def main() -> tuple[int, str]:
        made = router.to_web_handler(app, disable_logger=True)
        try:
            request = WebRequest("http://localhost/admin/stats", headers=headers)
            response = await made.handler(request)
            return response.status, await response.text()
        finally:
            await made.dispose()

    return asyncio.run(main())


@pytest.mark.parametrize(
    "sub_app",
    [
        pytest.param(_ADMIN, id="only serves sub-app routes through the mount"),
        pytest.param(
            _ADMIN.pipe(layer.provide(router.layer)),
            id="only serves routes of a sub-app that provides HttpRouter.layer through the mount",
        ),
    ],
)
def test_only_serves_sub_app_routes_through_the_mount(
    sub_app: fx.Layer[Never, Never, HttpRouter],
) -> None:
    """(pyfect) toHttpEffect sub-apps, Effect's two titles taken from a table: a sub-app's routes
    are reached only through the handler that mounts it, never around its check."""

    def guard(admin: _App) -> _App:
        def check(request: ServerRequest) -> _App:
            if request.headers.get("authorization") != "Bearer admin":
                return effect.succeed(server_response.text("unauthorized", status=401))
            return admin

        return HttpServerRequest().flat_map(check)

    app = _mounted(sub_app, "*", "/admin/*", guard)
    assert _fetch_admin(app, {}) == (401, "unauthorized")
    assert _fetch_admin(app, {"authorization": "Bearer admin"}) == (200, "admin stats")


def test_mounts_a_sub_app_at_one_of_its_own_routes() -> None:
    """toHttpEffect sub-apps / mounts a sub-app at one of its own routes"""
    app = _mounted(_ADMIN, "GET", "/admin/stats", lambda admin: admin)
    assert _fetch_admin(app, {}) == (200, "admin stats")


@testing.effect
def test_serve_does_not_reuse_a_router_layer_memoized_outside_it() -> Any:
    """serve does not reuse an HttpRouter.layer memoized outside it"""
    served: list[server.HttpApp] = []
    http_server = server.make(
        address=inet_address_unsafe(ipv4_loopback, 0),
        serve=lambda app, _middleware: effect.sync(lambda: served.append(app)),
    )
    outside = router.add("GET", "/outside", server_response.text("outside")).pipe(
        layer.provide(router.layer)
    )
    app = router.serve(
        router.add("GET", "/inside", server_response.text("inside")),
        disable_logger=True,
        disable_listen_log=True,
    ).pipe(layer.provide_merge(outside))
    yield from app.pipe(layer.provide(layer.succeed(HttpServer, http_server))).build()

    def status(path: str) -> Any:
        return (
            served[0]
            .catch_cause(lambda cause: cause_response(cause).map(lambda found: found[0]))
            .map(lambda response: response.status)
            .pipe(
                fx.provide_service(
                    HttpServerRequest, request_from_web(WebRequest(f"http://localhost{path}"))
                )
            )
        )

    assert (yield from status("/inside")) == 200
    assert (yield from status("/outside")) == 404


@pytest.mark.parametrize("ignore_duplicate_slashes", [True, False])
def test_preserves_the_local_url_with_ignore_duplicate_slashes(
    ignore_duplicate_slashes: bool,
) -> None:
    """preserves the local URL with ignoreDuplicateSlashes=${ignoreDuplicateSlashes}"""
    config = find_my_way.RouterConfig(ignore_duplicate_slashes=ignore_duplicate_slashes)
    routes = router.use(
        lambda service: service.prefixed("/api//v1").add("GET", "/users", _echo_url)
    )
    path = "/api/v1/users?x=1" if ignore_duplicate_slashes else "/api//v1/users?x=1"
    assert _fetch_text(routes, path, config) == "/users?x=1"


def test_removes_a_matched_prefix_containing_semicolon_when_use_semicolon_delimiter_is_false() -> (
    None
):
    """removes a matched prefix containing ; when useSemicolonDelimiter is false"""
    routes = router.use(
        lambda service: service.prefixed("/tenants/:tenant").add("GET", "/users", _echo_url)
    )
    config = find_my_way.RouterConfig(use_semicolon_delimiter=False)
    assert _fetch_text(routes, "/tenants/acme;v=1/users?x=1", config) == "/users?x=1"


def test_nests_a_prefixed_sub_router_beneath_a_prefixed_parent_router() -> None:
    """nests a prefixed sub-router beneath a prefixed parent router"""
    routes = router.use(
        lambda service: service.prefixed("/app").add("GET", "/users", _echo_url)
    ).pipe(layer.provide(_layer_prefixed("/api")))
    assert _fetch_text(routes, "/api/app/users") == "/users"


def test_nests_a_prefix_route_prefix_beneath_a_prefixed_parent_router() -> None:
    """nests a prefixRoute prefix beneath a prefixed parent router"""
    users = router.route("GET", "/users", _echo_url).pipe(router.prefix_route("/app"))
    routes = router.use(lambda service: service.add_all([users])).pipe(
        layer.provide(_layer_prefixed("/api"))
    )
    assert _fetch_text(routes, "/api/app/users") == "/users"


def test_describes_route_misses_caused_by_max_param_length() -> None:
    """describes route misses caused by maxParamLength"""

    def lookup(method: str, path: str) -> fx.Effect[HttpServerResponse, Any]:
        @fx.fn
        def build():
            service = yield from HttpRouter()
            yield from service.add("GET", "/addresses/:address", server_response.text("ok"))
            return (yield from service.as_http_effect())

        request = request_from_web(WebRequest(f"http://localhost{path}", method=method))
        return scoped(
            build()
            .pipe(fx.provide(router.layer))
            .pipe(
                effect.provide_service(RouterConfig, find_my_way.RouterConfig(max_param_length=5))
            )
            .pipe(effect.provide_service(HttpServerRequest, request))
        )

    def not_found(method: str, path: str) -> str | None:
        exit = fx.run_blocking_exit(lookup(method, path))
        assert isinstance(exit, Failure)
        error = exit.cause.squash()
        assert isinstance(error, HttpServerError)
        assert isinstance(error.reason, RouteNotFound)
        return error.reason.description

    assert fx.run_blocking(lookup("GET", "/addresses/abcde")).status == 200
    limit = "path parameter is longer than maxParamLength (5)"
    assert not_found("GET", "/addresses/abcdef") == limit
    assert not_found("HEAD", "/addresses/abcdef") == limit
    assert not_found("GET", "/missing") is None


# --- HttpEffect.test.ts / HttpDecompression.test.ts ---------------------------------


def test_runs_pre_response_handlers_registered_in_a_prefix_sliced_route() -> None:
    """runs pre-response handlers registered in a prefix-sliced route"""

    def handler(request: ServerRequest) -> fx.Effect[HttpServerResponse, Never, HttpServerRequest]:
        return append_pre_response_handler(
            lambda _request, response: effect.succeed(
                response.set_header("x-pre-response", "applied")
            )
        ).as_(server_response.text(request.url))

    routes = router.use(lambda service: service.prefixed("/api").add("GET", "/hello", handler))

    async def main() -> tuple[str | None, str]:
        made = router.to_web_handler(routes, disable_logger=True)
        try:
            response = await made.handler(WebRequest("http://localhost/api/hello"))
            return response.get("x-pre-response"), await response.text()
        finally:
            await made.dispose()

    assert asyncio.run(main()) == ("applied", "/hello")


def test_decompresses_bodies_for_routes_under_a_prefixed_router() -> None:
    """decompresses bodies for routes under a prefixed router"""

    def echo(request: ServerRequest) -> fx.Effect[HttpServerResponse, Any]:
        return request.text.map(server_response.text)

    routes = router.use(lambda service: service.prefixed("/api").add("POST", "/echo", echo))

    async def main() -> tuple[int, str]:
        made = router.to_web_handler(routes, disable_logger=True, middleware=decompression())
        try:
            response = await made.handler(
                WebRequest(
                    "http://localhost/api/echo",
                    method="POST",
                    body=gzip.compress(BIG_JSON.encode()),
                    headers={"content-encoding": "gzip"},
                )
            )
            return response.status, await response.text()
        finally:
            await made.dispose()

    assert asyncio.run(main()) == (200, BIG_JSON)
