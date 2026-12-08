"""Ports of Effect's rpc/RpcServer.test.ts, and the "request defect
isolation over HTTP" cases of platform-node/test/RpcServer.test.ts. Each
test's docstring is the Effect test title, prefixed by its describe block.

A Web handler of the server answers the POSTs (Effect's
``HttpEffect.toWebHandler``).

Omitted:
- "finalizes an aborted ... HTTP RPC before output": aborting the Web
  request of an in-process handler is covered by the web handler tests.
- "decodes payloads with the ParseOptions annotation": pyfect has no
  request resolvers inside schema transformations.
- "closes a socket when the serialization buffer limit is exceeded":
  covered by test_rpc_serialization.py's max buffer size cases.
"""

# pyright: reportUnknownLambdaType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any, TypedDict

import pytest

import pyfect as fx
from pyfect import effect, layer, schedule, stream
from pyfect import error_reporter as ErrorReporter
from pyfect import exit as Exit
from pyfect import schema as S
from pyfect.cause import Die
from pyfect.http import router, uvicorn_server
from pyfect.http.web import WebRequest, WebResponse
from pyfect.layer import Layer
from pyfect.pubsub import PubSub
from pyfect.rpc import RpcGroup, RpcMiddleware, RpcRequest, TracingEnabled, make
from pyfect.rpc import client as rpc_client
from pyfect.rpc import serialization as rs
from pyfect.rpc import server as rpc_server
from pyfect.rpc import test as rpc_test
from pyfect.rpc.message import ClientEnd, Eof, FromServer, Request, ResponseExit
from pyfect.rpc.middleware import MiddlewareOptions, SuccessValue
from pyfect.tracer import CurrentTracer, Ended, ExternalSpan, NativeSpan, SpanRequest, Tracer

type Handler = Callable[[WebRequest], Awaitable[WebResponse]]


def _serve(app: Layer[Any, Any, Any], use: Callable[[Handler], Awaitable[None]]) -> None:
    async def main() -> None:
        made = router.to_web_handler(app, disable_logger=True)
        try:
            await use(made.handler)
        finally:
            await made.dispose()

    asyncio.run(main())


def _message(defect: object) -> str:
    assert isinstance(defect, str)
    return defect


def _post(body: str) -> WebRequest:
    return WebRequest("http://test/rpc", method="POST", body=body)


def _http(group: type[RpcGroup], handlers: Layer[Any, Any, Any], serialization: Any) -> Any:
    return (
        rpc_server.layer_http(group, path="/rpc", protocol="http")
        .pipe(layer.provide(handlers))
        .pipe(layer.provide(serialization))
    )


class Ping(RpcGroup):
    ping = make("ping", success=S.String)


@pytest.mark.parametrize(
    "serialization",
    [rs.layer_ndjson, rs.layer_nd_json_rpc(), rs.layer_schema_binary()],
    ids=["ndjson", "ndJsonRpc", "schemaBinary"],
)
def test_returns_http_200_with_an_empty_body_for_an_empty_post(serialization: Any) -> None:
    """RpcServer / returns HTTP 200 with an empty body for an empty ${name} POST"""
    handlers = Ping.to_layer(Ping.handlers().handle(Ping.ping)(lambda _: effect.succeed("pong")))

    async def use(handler: Handler) -> None:
        response = await handler(_post(""))
        assert response.status == 200
        assert await response.text() == ""

    _serve(_http(Ping, handlers, serialization), use)


_NOT_A_NUMBER: Any = "not a number"
"""A handler's success that does not match its schema."""


class Empty(TypedDict):
    pass


class Age(RpcGroup):
    get_user_age = make("getUserAge", payload=S.Struct(Empty), success=S.Number)


def test_reports_success_encode_failures_with_the_rpc_tag() -> None:
    """RpcServer / reports success encode failures with the rpc tag"""
    reports: list[str] = []
    handlers = Age.to_layer(
        Age.handlers().handle(Age.get_user_age)(lambda _: effect.succeed(_NOT_A_NUMBER))
    )
    reporter = ErrorReporter.layer(
        [ErrorReporter.make(lambda report: reports.append(str(report.error)))]
    )
    app = _http(Age, handlers, rs.layer_ndjson).pipe(layer.provide(reporter))

    async def use(handler: Handler) -> None:
        response = await handler(
            _post('{"_tag":"Request","id":1,"tag":"getUserAge","payload":{},"headers":[]}\n')
        )
        body = json.loads(await response.text())
        message = 'Failed to encode response for RPC "getUserAge": Expected number\n  at ["value"]'
        assert body["exit"] == {"_tag": "Failure", "cause": [{"_tag": "Die", "defect": message}]}
        assert reports == [message]

    _serve(app, use)


class Swallow(RpcMiddleware, key="Swallow"):
    pass


class Encodes(RpcGroup):
    get_user_age = make("getUserAge", payload=S.Struct(Empty), success=S.Number)
    ages = make("ages", payload=S.Struct(Empty), success=S.Number, stream=True).middleware(Swallow)


class Watching(RpcGroup):
    watch = make("Watch", success=S.Number, stream=True).annotate(TracingEnabled, "none")


def test_a_silent_subscription_can_trace_acquisition_using_only_the_propagated_caller_span() -> (
    None
):
    """RpcServer / a silent subscription can trace acquisition using only the propagated caller span"""  # noqa: E501
    spans: list[NativeSpan] = []

    def make_span(request: SpanRequest) -> NativeSpan:
        made = NativeSpan(request)
        spans.append(made)
        return made

    caller = ExternalSpan("caller-span", "caller-trace", sampled=False)

    def body():
        feed = yield from PubSub[float].unbounded()
        acquired = fx.Deferred[None]()
        requests = yield from fx.Queue[Any].unbounded()

        def watch(request: RpcRequest[Any]) -> stream.Stream[float]:
            parent = request.remote_parent_span
            assert parent is not None
            return stream.unwrap(
                feed.subscribe()
                .with_span("Watch.subscribe", parent=parent)
                .tap(lambda _: acquired.succeed(None))
                .map(stream.from_subscription)
            )

        handlers = Watching.to_layer(Watching.handlers().handle(Watching.watch)(watch))
        cores: list[rpc_client.ClientCore] = []
        client, core = yield from rpc_client.make_no_serialization(
            Watching, lambda sent: requests.offer(sent.message).as_void()
        )
        cores.append(core)
        server = yield from rpc_server.make_no_serialization(
            Watching,
            lambda response: cores[0].write(response),  # noqa: PLW0108 (made above)
        ).pipe(fx.provide(handlers))
        # Only the message crosses from the caller to the server fiber.
        yield from (
            stream.from_queue(requests)
            .run_for_each(lambda message: server.write(0, message))
            .fork_scoped()
        )
        yield from client.watch().run_drain().with_parent_span(caller).fork_scoped()
        yield from acquired.wait()
        assert [span.name for span in spans] == ["Watch.subscribe"]
        assert spans[0].parent == caller
        assert isinstance(spans[0].status, Ended)

    program = fx.scoped(effect.gen(body)).pipe(
        effect.provide_service(CurrentTracer, Tracer.make(make_span))
    )
    fx.run_blocking(program.timeout("10 seconds").or_die())


def test_a_request_with_a_span_id_but_no_trace_id_has_no_remote_parent() -> None:
    """RpcServer / a request with a span ID but no trace ID has no remote parent"""

    class Pinging(RpcGroup):
        ping = make("Ping")

    def body():
        observed = fx.Deferred[ExternalSpan | None]()
        handlers = Pinging.to_layer(
            Pinging.handlers().handle(Pinging.ping)(
                lambda request: observed.succeed(request.remote_parent_span).as_void()
            )
        )
        server = yield from rpc_server.make_no_serialization(
            Pinging, lambda _response: effect.void
        ).pipe(fx.provide(handlers))
        yield from server.write(0, Request("1", "Ping", None, span_id="orphan"))
        assert (yield from observed.wait()) is None

    fx.run_blocking(fx.scoped(effect.gen(body)).timeout("5 seconds").or_die())


class Observe(RpcMiddleware, key="Observe"):
    pass


class ServerTraced(RpcGroup):
    ping = make("Ping").annotate(TracingEnabled, "server").middleware(Observe)


def test_server_only_tracing_parents_the_server_span_on_the_caller_span() -> None:
    """Not an Effect title: with ``TracingEnabled`` ``"server"`` the client makes no span but
    sends its caller's, which parents the server span and reaches middleware."""
    spans: list[NativeSpan] = []

    def make_span(request: SpanRequest) -> NativeSpan:
        made = NativeSpan(request)
        spans.append(made)
        return made

    seen: list[ExternalSpan | None] = []

    def observe(eff: Any, options: MiddlewareOptions) -> Any:
        seen.append(options.remote_parent_span)
        return eff

    def body():
        handlers = ServerTraced.to_layer(
            ServerTraced.handlers().handle(ServerTraced.ping)(lambda _: effect.void)
        ).pipe(layer.provide_merge(layer.succeed(Observe, observe)))
        cores: list[rpc_client.ClientCore] = []
        server = yield from rpc_server.make_no_serialization(
            ServerTraced,
            lambda response: cores[0].write(response),  # noqa: PLW0108 (made below)
        ).pipe(fx.provide(handlers))
        client, core = yield from rpc_client.make_no_serialization(
            ServerTraced, lambda sent: server.write(0, sent.message)
        )
        cores.append(core)
        yield from client.ping().with_span("caller")

    program = fx.scoped(effect.gen(body)).pipe(
        effect.provide_service(CurrentTracer, Tracer.make(make_span))
    )
    fx.run_blocking(program.timeout("10 seconds").or_die())
    caller, server_span = (
        next(span for span in spans if span.name == name) for name in ("caller", "Ping")
    )
    assert sorted(span.kind for span in spans) == ["internal", "server"]
    parent = server_span.parent
    assert isinstance(parent, ExternalSpan)
    assert (parent.trace_id, parent.span_id) == (caller.trace_id, caller.span_id)
    assert [(s.trace_id, s.span_id) for s in seen if s is not None] == [
        (caller.trace_id, caller.span_id)
    ]


def test_records_effect_and_stream_encode_defects_on_server_spans() -> None:
    """RpcServer / records effect and stream encode defects on server spans, even when middleware swallows them"""  # noqa: E501
    spans: list[NativeSpan] = []

    def span(request: SpanRequest) -> NativeSpan:
        made = NativeSpan(request)
        spans.append(made)
        return made

    handlers = Encodes.to_layer(
        Encodes.handlers()
        .handle(Encodes.get_user_age)(lambda _: effect.succeed(_NOT_A_NUMBER))
        .handle(Encodes.ages)(lambda _: stream.make(_NOT_A_NUMBER))
    )
    swallow = layer.succeed(
        Swallow, lambda eff, _options: eff.catch_defect(lambda _: effect.succeed(SuccessValue()))
    )
    app = (
        _http(Encodes, handlers, rs.layer_ndjson)
        .pipe(layer.provide(swallow))
        .pipe(layer.provide(layer.succeed(CurrentTracer, Tracer.make(span))))
    )

    async def use(handler: Handler) -> None:
        await (
            await handler(
                _post(
                    '{"_tag":"Request","id":1,"tag":"getUserAge","payload":{},"headers":[]}\n'
                    '{"_tag":"Request","id":2,"tag":"ages","payload":{},"headers":[]}\n'
                )
            )
        ).text()

    _serve(app, use)

    def defects(exit: Any) -> list[str]:
        assert isinstance(exit, Exit.Failure)
        return [_message(defect) for defect in exit.cause.defects]

    ended = {
        span.name: span.status.exit
        for span in spans
        if span.kind == "server" and isinstance(span.status, Ended)
    }
    assert {name: defects(exit) for name, exit in ended.items()} == {
        "getUserAge": [
            'Failed to encode response for RPC "getUserAge": Expected number\n  at ["value"]'
        ],
        "ages": ['Failed to encode response for RPC "ages": Expected number\n  at [0]'],
    }


@pytest.mark.parametrize("disable_fatal_defects", [False, True])
def test_rpc_test_handler_defects(disable_fatal_defects: bool) -> None:
    """rpc/RpcClient.test.ts: RpcTest handler defects with disableFatalDefects: ${disableFatalDefects}"""  # noqa: E501

    class Group(RpcGroup):
        block = make("Block", success=S.String)
        boom = make("Boom")

    def body():
        started = fx.Deferred[None]()
        release = fx.Deferred[None]()
        handlers = Group.to_layer(
            Group.handlers()
            .handle(Group.block)(
                lambda _: started.succeed(None).flat_map(lambda _: release.wait()).as_("ok")
            )
            .handle(Group.boom)(lambda _: effect.die("boom"))
        )
        client = yield from rpc_test.make_client(
            Group, disable_fatal_defects=disable_fatal_defects
        ).pipe(fx.provide(handlers))
        blocked = (
            yield from client.block().catch_defect(lambda d: effect.succeed(_message(d))).fork()
        )
        yield from started.wait()
        assert (
            yield from client.boom().catch_defect(lambda d: effect.succeed(_message(d)))
        ) == "boom"
        yield from release.succeed(None)
        assert (yield from blocked.join()) == ("ok" if disable_fatal_defects else "boom")

    fx.run_blocking(fx.scoped(effect.gen(body)).timeout("5 seconds").or_die())


# --- platform-node: request defect isolation over HTTP --------------------------------


class Ok(RpcGroup):
    ok = make("Ok", success=S.String)


class StringValue(TypedDict):
    value: str


class NumberValue(TypedDict):
    value: float


class ServerGroup(RpcGroup):
    ok = Ok.ok
    invalid = make("Invalid", payload=S.Struct(StringValue))


class ClientGroup(RpcGroup):
    ok = Ok.ok
    missing = make("Missing")
    missing_with_schemas = make("MissingWithSchemas", success=S.Number, error=S.String)
    invalid = make("Invalid", payload=S.Struct(NumberValue))


def _isolation_client(body: Any, serialization: Any = rs.layer_json) -> Any:
    handlers = ServerGroup.to_layer(
        ServerGroup.handlers()
        .handle(ServerGroup.ok)(lambda _: effect.succeed("ok"))
        .handle(ServerGroup.invalid)(lambda _: effect.succeed(None))
    )
    server = router.serve(
        rpc_server.layer(ServerGroup)
        .pipe(layer.provide(handlers))
        .pipe(layer.provide_merge(rpc_server.layer_protocol_http("/rpc")))
        .pipe(layer.provide(serialization)),
        disable_logger=True,
        disable_listen_log=True,
    )
    protocol = (
        rpc_client.layer_protocol_http(
            "", transform_client=lambda c: c.map_request(lambda r: r.append_url("/rpc"))
        )
        .pipe(layer.provide_merge(server))
        .pipe(layer.provide(uvicorn_server.layer_test()))
        .pipe(layer.provide(serialization))
    )
    program = fx.scoped(effect.gen(body)).pipe(fx.provide(protocol))
    return fx.run_blocking(program.timeout("10 seconds").or_die())


@pytest.mark.parametrize("tag", ["Missing", "MissingWithSchemas"])
def test_json_unknown_tag_fails_only_its_request(tag: str) -> None:
    """RpcServer / request defect isolation over HTTP / JSON: unknown tag ${tag} fails only its request and the client remains reusable"""  # noqa: E501

    def body():
        client = yield from rpc_client.make(ClientGroup)
        assert (yield from client.ok()) == "ok"
        call = client.missing if tag == "Missing" else client.missing_with_schemas
        missing = yield from call().exit()
        assert (yield from client.ok()) == "ok"
        assert missing == Exit.die(f"Unknown request tag: {tag}")

    _isolation_client(body)


def test_json_an_invalid_payload_fails_only_its_request() -> None:
    """RpcServer / request defect isolation over HTTP / JSON: an invalid payload fails only its request and the client remains reusable"""  # noqa: E501

    def body():
        client = yield from rpc_client.make(ClientGroup)
        assert (yield from client.ok()) == "ok"
        invalid = yield from client.invalid({"value": 42}).exit()
        assert (yield from client.ok()) == "ok"
        assert isinstance(invalid, Exit.Failure)
        assert len(invalid.cause.reasons) == 1
        diagnostic = _message(invalid.cause.squash())
        assert "Expected string" in diagnostic
        assert 'at ["value"]' in diagnostic

    _isolation_client(body)


_FINGERPRINT_DIAGNOSTIC = "Expected matching layout fingerprint"
"""Fingerprinted payloads need both peers to share the schema, so a mismatch is
reported as a fingerprint error instead of the original diagnostic."""
_BINARY_CASES = [
    pytest.param(
        rs.layer_schema_binary(), None, ["Missing key", 'at ["value"]'], id="SchemaBinary"
    ),
    pytest.param(
        rs.layer_schema_binary(fingerprint_payloads=True),
        _FINGERPRINT_DIAGNOSTIC,
        [_FINGERPRINT_DIAGNOSTIC],
        id="SchemaBinary with fingerprints",
    ),
]


@pytest.mark.parametrize("tag", ["Missing", "MissingWithSchemas"])
@pytest.mark.parametrize(("serialization", "unknown_tag", "invalid"), _BINARY_CASES)
def test_binary_unknown_tag_fails_only_its_request(
    serialization: Any, unknown_tag: str | None, invalid: list[str], tag: str
) -> None:
    """RpcServer / request defect isolation over HTTP / ${name}: unknown tag ${tag} fails only its request and the client remains reusable"""  # noqa: E501

    def body():
        client = yield from rpc_client.make(ClientGroup)
        assert (yield from client.ok()) == "ok"
        call = client.missing if tag == "Missing" else client.missing_with_schemas
        missing = yield from call().exit()
        assert (yield from client.ok()) == "ok"
        if unknown_tag is None:
            assert missing == Exit.die(f"Unknown request tag: {tag}")
        else:
            assert isinstance(missing, Exit.Failure)
            assert len(missing.cause.reasons) == 1
            assert unknown_tag in str(missing.cause.squash())

    _isolation_client(body, serialization)


@pytest.mark.parametrize(("serialization", "unknown_tag", "invalid"), _BINARY_CASES)
def test_binary_an_invalid_payload_fails_only_its_request(
    serialization: Any, unknown_tag: str | None, invalid: list[str]
) -> None:
    """RpcServer / request defect isolation over HTTP / ${name}: an invalid payload fails only its request and the client remains reusable"""  # noqa: E501

    def body():
        client = yield from rpc_client.make(ClientGroup)
        assert (yield from client.ok()) == "ok"
        exit = yield from client.invalid({"value": 42}).exit()
        assert (yield from client.ok()) == "ok"
        assert isinstance(exit, Exit.Failure)
        assert len(exit.cause.reasons) == 1
        diagnostic = _message(exit.cause.squash())
        for expected in invalid:
            assert expected in diagnostic

    _isolation_client(body, serialization)


# --- platform-node: Ticker isolation over TCP ------------------------------------------


def _ticker_survives[G: TickerClient | Booming](
    group: type[G],
    server: Any,
    failing_call: Callable[[G], Any],
) -> None:
    """Effect's ``assertTickerSurvives``: a failing sibling call does not
    affect an in-flight ``Ticker`` stream on the same connection."""
    from pyfect import socket as fx_socket
    from pyfect.socket import server as socket_server
    from pyfect.socket.server import SocketServer

    def port() -> Any:
        return SocketServer().map(lambda s: fx_socket.layer_net(s.address.port, "127.0.0.1"))  # pyright: ignore[reportAttributeAccessIssue]

    client_protocol = (
        rpc_client.layer_protocol_socket()
        .pipe(layer.provide(layer.unwrap(port())))
        .pipe(layer.provide(rs.layer_ndjson))
    )
    served = server.pipe(layer.provide_merge(socket_server.layer(0, "127.0.0.1")))

    def body():
        client = yield from rpc_client.make(group)
        received: list[float] = []
        ticker = (
            yield from client.ticker()
            .run_for_each(lambda value: effect.sync(lambda: received.append(value)))
            .fork()
        )
        enough = effect.suspend(
            lambda: effect.succeed(None) if len(received) >= 2 else effect.fail("not yet")
        )
        yield from enough.retry(schedule=schedule.spaced("50 millis"), times=200)
        before = len(received)
        assert before >= 2
        yield from failing_call(client)
        yield from fx.sleep("300 millis")
        after = len(received)
        status = ticker.poll_unsafe()
        yield from ticker.interrupt()
        assert status is None, "Ticker stream must still be running"
        assert after > before, "Ticker stream must keep emitting"

    program = fx.scoped(effect.gen(body)).pipe(
        fx.provide(client_protocol.pipe(layer.provide_merge(served)))
    )
    fx.run_blocking(program.timeout("30 seconds").or_die())


def _ticker_rpc() -> Any:
    return make("Ticker", success=S.Number, stream=True)


class GhostValue(TypedDict):
    value: str


class TickerServer(RpcGroup):
    ticker = _ticker_rpc()


class TickerClient(RpcGroup):
    ticker = TickerServer.ticker
    ghost = make("Ghost", payload=S.Struct(GhostValue), success=S.String)


def test_an_unknown_request_tag_fails_only_its_own_request() -> None:
    """RpcServer / unknown-tag isolation / an unknown request tag fails only its own request, not other in-flight streams on the same connection"""  # noqa: E501
    handlers = TickerServer.to_layer(
        TickerServer.handlers().handle(TickerServer.ticker)(
            lambda _: stream.from_schedule(schedule.spaced("60 millis"))
        )
    )
    server = (
        rpc_server.layer(TickerServer)
        .pipe(layer.provide(handlers))
        .pipe(layer.provide_merge(rpc_server.layer_protocol_socket_server))
    )

    def ghost(client: TickerClient) -> Any:
        @effect.gen
        def run():
            exit = yield from client.ghost({"value": "boo"}).exit()
            assert isinstance(exit, Exit.Failure), "Ghost call should fail with the routing miss"

        return run

    _ticker_survives(TickerClient, server.pipe(layer.provide(rs.layer_ndjson)), ghost)


class Booming(RpcGroup):
    ticker = _ticker_rpc()
    boom = make("Boom", success=S.String)


def test_with_disable_fatal_defects_a_handler_defect_fails_only_its_own_request() -> None:
    """RpcServer / fatal-defect isolation / with disableFatalDefects a handler defect fails only its own request, not other in-flight streams"""  # noqa: E501
    handlers = Booming.to_layer(
        Booming.handlers()
        .handle(Booming.ticker)(lambda _: stream.from_schedule(schedule.spaced("60 millis")))
        .handle(Booming.boom)(lambda _: effect.die("boom"))
    )
    server = (
        rpc_server.layer(Booming, rpc_server.ServerOptions(disable_fatal_defects=True))
        .pipe(layer.provide(handlers))
        .pipe(layer.provide_merge(rpc_server.layer_protocol_socket_server))
    )

    def boom(client: Booming) -> Any:
        @effect.gen
        def run():
            exit = yield from client.boom().exit()
            assert isinstance(exit, Exit.Failure), "Boom call must fail with the handler defect"
            assert "boom" in _message(exit.cause.squash())

        return run

    _ticker_survives(Booming, server.pipe(layer.provide(rs.layer_ndjson)), boom)


class Throws(RpcMiddleware, key="Throws"):
    pass


class Throwing(RpcGroup):
    pending = make("pending", success=S.String)
    throws = make("throws", success=S.String)
    throws_stream = make("throwsStream", success=S.String, stream=True)
    throws_middleware = make("throwsMiddleware", success=S.String).middleware(Throws)


def test_isolates_synchronous_handler_and_middleware_throws_when_fatal_defects_are_disabled() -> (
    None
):
    """RpcServer / isolates synchronous handler and middleware throws when fatal defects are disabled"""  # noqa: E501

    def throws_middleware(_effect: object, _options: object) -> fx.Effect[Any]:
        raise RuntimeError("boom middleware")

    def throws(_: object) -> fx.Effect[str]:
        raise RuntimeError("boom")

    def throws_stream(_: object) -> stream.Stream[str]:
        raise RuntimeError("boom stream")

    def summarize(response: FromServer) -> object:
        if not isinstance(response, ResponseExit):
            return [type(response).__name__]
        if isinstance(response.exit, Exit.Success):
            return [response.request_id, ["Success", response.exit.value]]
        return [
            response.request_id,
            [
                ["Die", str(reason.defect)] if isinstance(reason, Die) else [type(reason).__name__]
                for reason in response.exit.cause.reasons
            ],
        ]

    def body():
        started = fx.Deferred[None]()
        release = fx.Deferred[None]()
        messages = yield from fx.Queue.unbounded()
        handlers = Throwing.to_layer(
            Throwing.handlers()
            .handle(Throwing.pending)(
                lambda _: started.succeed(None).flat_map(lambda _: release.wait()).as_("served")
            )
            .handle(Throwing.throws)(throws)
            .handle(Throwing.throws_stream)(throws_stream)
            .handle(Throwing.throws_middleware)(lambda _: effect.succeed("unreachable"))
        )
        server_effect = rpc_server.make_no_serialization(
            Throwing,
            lambda response: messages.offer(response).as_void(),
            rpc_server.ServerOptions(disable_fatal_defects=True),
        )
        server = yield from server_effect.pipe(fx.provide(handlers)).pipe(
            fx.provide(layer.succeed(Throws, throws_middleware))
        )

        def request(id: str, tag: str) -> Request:
            return Request(id, tag, None)

        yield from server.write(1, request("1", "pending"))
        yield from started.wait()
        yield from server.write(1, request("2", "throws"))
        yield from server.write(1, request("3", "throwsStream"))
        yield from server.write(1, request("4", "throwsMiddleware"))
        assert summarize((yield from messages.take())) == ["2", [["Die", "boom"]]]
        assert summarize((yield from messages.take())) == ["3", [["Die", "boom stream"]]]
        assert summarize((yield from messages.take())) == ["4", [["Die", "boom middleware"]]]
        yield from release.succeed(None)
        assert summarize((yield from messages.take())) == ["1", ["Success", "served"]]

    fx.run_blocking(fx.scoped(effect.gen(body)).timeout("5 seconds").or_die())


class _Page(TypedDict):
    page: float


class HeaderEcho(RpcGroup):
    sync = make("sync", payload=S.Struct(Empty), success=S.String)
    async_ = make(
        "async",
        payload=S.Struct(
            _Page,
            page=S.Finite.pipe(S.with_decoding_default_type(effect.yield_now().as_(1.0))),
        ),
        success=S.String,
    )


def test_fails_requests_with_malformed_headers_whether_the_payload_decodes_sync_or_not() -> None:
    """RpcServer / fails requests with malformed headers, whether the payload decodes synchronously or not"""  # noqa: E501

    def echo(request: Any) -> fx.Effect[str]:
        return effect.succeed(request.headers.get("x-a"))

    handlers = HeaderEcho.to_layer(
        HeaderEcho.handlers().handle(HeaderEcho.sync)(echo).handle(HeaderEcho.async_)(echo)
    )

    async def use(handler: Handler) -> None:
        async def post(tag: str, headers: object) -> tuple[int, str]:
            body = {"_tag": "Request", "id": "1", "tag": tag, "payload": {}, "headers": headers}
            response = await handler(_post(json.dumps(body) + "\n"))
            return response.status, await response.text()

        for tag in ["sync", "async"]:
            status, body = await post(tag, [["X-A", "b"]])
            assert status == 200
            assert json.loads(body)["exit"] == {"_tag": "Success", "value": "b"}
            for headers in [[{}], [[1, "b"]]]:
                status, body = await post(tag, headers)
                assert status == 200
                response = json.loads(body)
                assert response["_tag"] == "Exit"
                assert response["requestId"] == "1"
                assert response["exit"]["_tag"] == "Failure"
                assert response["exit"]["cause"][0]["_tag"] == "Die"

    _serve(_http(HeaderEcho, handlers, rs.layer_ndjson), use)


class Guard(RpcMiddleware, key="Guard"):
    pass


class DiscardGroup(RpcGroup):
    events = make("events", success=S.String, stream=True)
    guarded = make("guarded", success=S.String).middleware(Guard)
    boom = make("boom", success=S.String)


def _discard_server(release: fx.Deferred[None]) -> Any:
    def events(_: object) -> stream.Stream[str]:
        return stream.make("a", "b").concat(
            stream.from_effect(release.wait().flat_map(lambda _: effect.die("boom")))
        )

    def boom(_: object) -> fx.Effect[str]:
        raise RuntimeError("boom")

    handlers = DiscardGroup.to_layer(
        DiscardGroup.handlers()
        .handle(DiscardGroup.events)(events)
        .handle(DiscardGroup.guarded)(lambda _: effect.succeed("done"))
        .handle(DiscardGroup.boom)(boom)
    )
    guard = layer.succeed(Guard, lambda _handler, _options: effect.die("denied"))

    @effect.gen
    def make_server():
        messages = yield from fx.Queue[FromServer].unbounded()
        server = yield from rpc_server.make_no_serialization(
            DiscardGroup, lambda message: messages.offer(message).as_void()
        ).pipe(fx.provide(layer.merge(handlers, guard)))

        def request(
            id: str, tag: str, *, is_notification: bool = False, discard: bool = False
        ) -> fx.Effect[None]:
            message = Request(id, tag, None, is_notification=is_notification, discard=discard)
            return server.write(0, message)

        @effect.gen
        def take_until_client_end():
            yield from server.write(0, Eof())
            sent: list[FromServer] = []
            while not sent or not isinstance(sent[-1], ClientEnd):
                sent.append((yield from messages.take()))
            return sent

        return messages, request, take_until_client_end

    return make_server


@pytest.mark.parametrize(
    ("name", "marker"),
    [("notification", {"is_notification": True}), ("discarded call", {"discard": True})],
)
def test_sends_nothing_for_a_running_request_but_reports_its_failure(
    name: str, marker: dict[str, bool]
) -> None:
    """RpcServer / sends nothing for a running ${name}, but reports its failure"""
    reports: list[str] = []
    reporter = ErrorReporter.layer(
        [ErrorReporter.make(lambda report: reports.append(str(report.error)))]
    )

    def body():
        release = fx.Deferred[None]()
        messages, request, take_until_client_end = yield from _discard_server(release)
        yield from request("id", "events", **marker)
        if "discard" in marker:
            # Acknowledged once the handler starts, not when it ends.
            assert (yield from messages.take()) == ResponseExit(0, "id", Exit.succeed(None))
        # No chunks, no result and no defect, which would fail the client's other calls.
        yield from release.succeed(None)
        assert (yield from take_until_client_end) == [ClientEnd(0)]
        assert reports == ["boom"]

    fx.run_blocking(
        fx.scoped(effect.gen(body)).pipe(fx.provide(reporter)).timeout("5 seconds").or_die()
    )


def test_fails_a_discarded_call_with_its_own_exit_when_it_fails_before_its_acknowledgement() -> (
    None
):
    """RpcServer / fails a discarded call with its own Exit, not a Defect, when it fails before its acknowledgement"""  # noqa: E501

    def summarize(message: FromServer) -> object:
        if isinstance(message, ResponseExit) and isinstance(message.exit, Exit.Failure):
            squashed = message.exit.cause.squash()
            text = squashed if isinstance(squashed, str) else f"Error: {squashed}"
            return [message.request_id, text]
        return type(message).__name__

    def body():
        _messages, request, take_until_client_end = yield from _discard_server(fx.Deferred[None]())
        yield from request("middleware", "guarded", discard=True)
        yield from request("construction", "boom", discard=True)
        sent = yield from take_until_client_end
        assert [summarize(m) for m in sent] == [
            ["middleware", "denied"],
            ["construction", "Error: boom"],
            "ClientEnd",
        ]

    fx.run_blocking(
        fx.scoped(effect.gen(body))
        .pipe(fx.provide(ErrorReporter.layer([])))
        .timeout("5 seconds")
        .or_die()
    )


class WaitOnly(RpcGroup):
    wait = make("wait", payload=S.Struct(Empty))


def test_keeps_interrupting_disconnected_clients_while_an_on_disconnect_callback_is_pending() -> (
    None
):
    """RpcServer / keeps interrupting disconnected clients while an onDisconnect callback is pending"""  # noqa: E501

    def body():
        started = yield from fx.Queue[int].unbounded()
        interrupted = yield from fx.Queue[int].unbounded()
        observed = yield from fx.Queue[int].unbounded()
        disconnects = yield from fx.Queue[int].unbounded()
        writers: list[Any] = []

        def parts(write: Any) -> fx.Effect[rpc_server.ProtocolParts]:
            writers.append(write)
            return effect.succeed(
                rpc_server.ProtocolParts(
                    disconnects=disconnects,
                    send=lambda _id, _message: effect.void,
                    end=lambda _id: effect.void,
                    supports_ack=False,
                    supports_span_propagation=False,
                    codec_for=rs.json.codec_for,
                )
            )

        protocol = yield from rpc_server.with_run(parts)

        def wait(request: Any) -> fx.Effect[None]:
            client_id = request.client.id
            return (
                started.offer(client_id)
                .flat_map(lambda _: effect.never)
                .on_interrupt(interrupted.offer(client_id).as_void())
            )

        handlers = WaitOnly.to_layer(WaitOnly.handlers().handle(WaitOnly.wait)(wait))
        options = rpc_server.ServerOptions(
            on_disconnect=lambda client_id: observed.offer(client_id).flat_map(
                lambda _: effect.never
            )
        )
        yield from (
            rpc_server.make(WaitOnly, options)
            .pipe(effect.provide_service(rpc_server.ServerProtocol, protocol))
            .pipe(fx.provide(handlers))
            .fork_scoped()
        )
        yield from effect.yield_now()
        for client_id in [1, 2]:
            yield from writers[0](
                client_id,
                {"_tag": "Request", "id": "1", "tag": "wait", "payload": {}, "headers": []},
            )
            assert (yield from started.take()) == client_id
        yield from disconnects.offer(1)
        yield from disconnects.offer(2)
        assert [(yield from interrupted.take()), (yield from interrupted.take())] == [1, 2]
        assert [(yield from observed.take()), (yield from observed.take())] == [1, 2]

    fx.run_blocking(fx.scoped(effect.gen(body)).timeout("5 seconds").or_die())


def test_on_request_wraps_each_decoded_request_with_its_request() -> None:
    """``ServerOptions.on_request`` (Effect's ``RpcServer.make`` ``onRequest``) wraps the
    effect running each decoded request and is given the request."""

    def body():
        seen = yield from fx.Queue[tuple[str, str]].unbounded()
        sent = yield from fx.Queue[Any].unbounded()
        disconnects = yield from fx.Queue[int].unbounded()
        writers: list[Any] = []

        def parts(write: Any) -> fx.Effect[rpc_server.ProtocolParts]:
            writers.append(write)
            return effect.succeed(
                rpc_server.ProtocolParts(
                    disconnects=disconnects,
                    send=lambda _id, message: sent.offer(message).as_void(),
                    end=lambda _id: effect.void,
                    supports_ack=False,
                    supports_span_propagation=False,
                    codec_for=rs.json.codec_for,
                )
            )

        protocol = yield from rpc_server.with_run(parts)
        handlers = WaitOnly.to_layer(
            WaitOnly.handlers().handle(WaitOnly.wait)(lambda _: effect.void)
        )

        def on_request(run: fx.Effect[Any, Any, Any], request: Any) -> fx.Effect[Any, Any, Any]:
            return seen.offer((request.tag, str(request.id))).and_then(run)

        yield from (
            rpc_server.make(WaitOnly, rpc_server.ServerOptions(on_request=on_request))
            .pipe(effect.provide_service(rpc_server.ServerProtocol, protocol))
            .pipe(fx.provide(handlers))
            .fork_scoped()
        )
        yield from effect.yield_now()
        yield from writers[0](
            1, {"_tag": "Request", "id": "7", "tag": "wait", "payload": {}, "headers": []}
        )
        assert (yield from seen.take()) == ("wait", "7")
        assert (yield from sent.take())["_tag"] == "Exit"

    fx.run_blocking(fx.scoped(effect.gen(body)).timeout("5 seconds").or_die())


class _EchoPayload(TypedDict):
    value: str


class EchoGroup(RpcGroup):
    echo = make("echo", payload=S.Struct(_EchoPayload), success=S.String)


def test_reports_requests_rejected_before_dispatch_to_on_invalid_request_without_changing_the_replies() -> (  # noqa: E501
    None
):
    """RpcServer / reports requests rejected before dispatch to onInvalidRequest without changing the replies

    Adapted: the defect of an invalid id writes it as Python does (``None``, Effect ``null``),
    and the invalid headers are ``5``, as ``None`` here means no headers."""  # noqa: E501

    def body():
        events: list[Any] = []
        disconnects = yield from fx.Queue[int].unbounded()
        writers: list[Any] = []

        def send(_client: int, response: Any) -> fx.Effect[None]:
            # Recorded at once, to catch replies sent before the hook.
            return effect.sync(lambda: events.append(response))

        def parts(write: Any) -> fx.Effect[rpc_server.ProtocolParts]:
            writers.append(write)
            return effect.succeed(
                rpc_server.ProtocolParts(
                    disconnects=disconnects,
                    send=send,
                    end=lambda _id: effect.void,
                    supports_ack=False,
                    supports_span_propagation=False,
                    codec_for=rs.json.codec_for,
                )
            )

        protocol = yield from rpc_server.with_run(parts)

        def on_invalid_request(invalid: rpc_server.InvalidRequest) -> fx.Effect[None]:
            # Mutations and defects must preserve replies and keep the server running.
            def record() -> None:
                events.append(
                    {
                        "reason": invalid.reason,
                        "message": invalid.message,
                        "clientId": invalid.client_id,
                        "request": dict(invalid.request),
                    }
                )
                request = invalid.request
                assert isinstance(request, dict)
                request["isNotification"] = request.get("isNotification") is not True

            return effect.sync(record).and_then(effect.die("boom"))

        handlers = EchoGroup.to_layer(
            EchoGroup.handlers().handle(EchoGroup.echo)(
                lambda request: effect.succeed(request.payload["value"])
            )
        )
        yield from (
            rpc_server.make(
                EchoGroup, rpc_server.ServerOptions(on_invalid_request=on_invalid_request)
            )
            .pipe(effect.provide_service(rpc_server.ServerProtocol, protocol))
            .pipe(fx.provide(handlers))
            .fork_scoped()
        )
        yield from effect.yield_now()

        unknown_tag = {"_tag": "Request", "id": "1", "tag": "unknown", "payload": {}, "headers": []}
        invalid_payload = {
            "_tag": "Request",
            "id": "2",
            "tag": "echo",
            "payload": {"value": 1},
            "headers": [],
        }
        invalid_headers = {
            "_tag": "Request",
            "id": "3",
            "tag": "echo",
            "payload": {"value": "a"},
            "headers": 5,
        }
        invalid_id = {
            "_tag": "Request",
            "id": None,
            "tag": "echo",
            "payload": {"value": "a"},
            "headers": [],
        }
        notification = {**unknown_tag, "id": "", "isNotification": True}
        for request in [unknown_tag, invalid_payload, invalid_headers, invalid_id, notification]:
            yield from writers[0](1, dict(request))
        yield from writers[0](
            1,
            {"_tag": "Request", "id": "4", "tag": "echo", "payload": {"value": "a"}, "headers": []},
        )
        for _ in range(1000):
            if len(events) >= 10:
                break
            yield from effect.yield_now()

        payload_message = 'Expected string\n  at ["value"]'

        def die(request_id: str, defect: str) -> dict[str, Any]:
            return {
                "_tag": "Exit",
                "requestId": request_id,
                "exit": {"_tag": "Failure", "cause": [{"_tag": "Die", "defect": defect}]},
            }

        def event(reason: str, message: str, request: dict[str, Any]) -> dict[str, Any]:
            return {"reason": reason, "message": message, "clientId": 1, "request": request}

        assert json.loads(json.dumps(events)) == [
            event("UnknownTag", "Unknown request tag: unknown", unknown_tag),
            die("1", "Unknown request tag: unknown"),
            event("InvalidPayload", payload_message, invalid_payload),
            die("2", payload_message),
            event("InvalidHeaders", "Invalid request headers", invalid_headers),
            die("3", "Invalid request headers"),
            event("InvalidId", "Invalid request id: None", invalid_id),
            {"_tag": "Defect", "defect": "Invalid request id: None"},
            event("UnknownTag", "Unknown request tag: unknown", notification),
            {"_tag": "Exit", "requestId": "4", "exit": {"_tag": "Success", "value": "a"}},
        ]

    fx.run_blocking(fx.scoped(effect.gen(body)).timeout("5 seconds").or_die())
