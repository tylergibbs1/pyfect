"""A request value whose schema is ``Redacted`` never reaches the text of a span, an error or
a log, however the schema wraps it. Effect's own titles for this (Effect-TS/effect#10850) are in
``tests/oracle/test_http_api_client.py`` and ``test_http_api_builder.py``; here are the shapes
and sinks they leave out."""

# Groups made with ``HttpApiGroup.make`` type their endpoints as ``Any``.
# pyright: reportUnknownLambdaType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

import asyncio
import gzip
import traceback
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from oracle._http_api import api_layer, struct

import pyfect as fx
from pyfect import effect, layer, logger, redacted
from pyfect import schema as S
from pyfect.context import Context
from pyfect.http import response, router, server
from pyfect.http.client import HttpClient, HttpClientService, TracerHeaderFilter
from pyfect.http.client import make as make_http_client
from pyfect.http.error import HttpClientError, InvalidUrlError
from pyfect.http.middleware import decompression
from pyfect.http.request import HttpClientRequest
from pyfect.http.response import HttpClientResponse
from pyfect.http.server_request import HttpServerRequest
from pyfect.http.web import WebRequest
from pyfect.http_api import builder, client, get_group
from pyfect.http_api import endpoint as ep
from pyfect.http_api import test as api_test
from pyfect.http_api.api import HttpApi, RedactedNames
from pyfect.http_api.group import HttpApiGroup
from pyfect.logger import Logger
from pyfect.redacted import Redacted
from pyfect.schema import transformation as T
from pyfect.scope import scoped
from pyfect.tracer import NativeSpan, SpanRequest, Tracer

SECRET = S.RedactedFromValue(S.String)
HIDDEN = redacted.make("s3cret")

type Answer = Callable[[HttpClientRequest], HttpClientResponse]


def _http(sent: list[str], answer: Answer | None = None) -> HttpClientService[Any]:
    def send(request: HttpClientRequest, url: fx.Url, *_: Any) -> Any:
        sent.append(url.href)
        return effect.succeed(
            response.make(request, status=204) if answer is None else answer(request)
        )

    return make_http_client(send)


def _spans(program: Callable[[], Any]) -> tuple[list[Mapping[str, object]], Any]:
    """The attributes of the spans ``program`` records, every header kept, and its result."""
    spans: list[NativeSpan] = []

    def make(request: SpanRequest) -> NativeSpan:
        spans.append(NativeSpan(request))
        return spans[-1]

    result = fx.run_blocking(
        scoped(effect.gen(program))
        .with_tracer(Tracer(make))
        .pipe(fx.provide_service(TracerHeaderFilter, lambda _name, _phase: True))
    )
    return [span.attributes for span in spans], result


def _group(*endpoints: Any) -> tuple[Any, Any]:
    group = HttpApiGroup.make("test").add(*endpoints)
    return HttpApi.make("Api").add(group), group


def _calling(http: HttpClientService[Any], endpoint: Any, **request: Any) -> Callable[[], Any]:
    """A program calling ``endpoint``'s client method over ``http``."""
    api, group = _group(endpoint)

    def program() -> Any:
        made = yield from client.make_with(api, http_client=http, base_url="http://test")
        method = get_group(made, group).method(endpoint.identifier)
        return (yield from method.response_only(**request))

    return program


class Search(S.Class, identifier="Search"):
    """A query as a schema class."""

    token: Redacted[str] = S.field(SECRET)
    t: str = S.field(S.String)


def _tree() -> Any:
    return _TREE


_TREE: Any = struct({"secret": SECRET, "next": S.suspend(_tree)}, optional=["next"])
_REVEALED = SECRET.pipe(
    S.decode_to(S.String, T.transform(decode=redacted.value, encode=redacted.make))
)


@pytest.mark.parametrize(
    ("schema", "value"),
    [
        (SECRET, HIDDEN),
        (S.Union(SECRET, S.Literal("none")), HIDDEN),
        (S.Array(SECRET), [HIDDEN]),
        (S.NonEmptyArray(SECRET), [HIDDEN, HIDDEN]),
        (S.Record(S.String, SECRET), {"k": HIDDEN}),
        (S.from_json_string(struct({"k": SECRET})), {"k": HIDDEN}),
        (S.suspend(_tree), {"secret": HIDDEN, "next": {"secret": HIDDEN}}),
        # Decoded to a plain string, but a Redacted on the way.
        (_REVEALED, "s3cret"),
    ],
    ids=["optional", "union", "array", "non-empty", "record", "json", "recursive", "transformed"],
)
def test_a_query_value_is_hidden_however_its_schema_wraps_the_redacted(
    schema: Any, value: object
) -> None:
    sent: list[str] = []
    find = ep.get("find", "/find", query=struct({"a": schema, "t": S.String}, optional=["a"]))
    [attributes], _ = _spans(_calling(_http(sent), find, query={"a": value, "t": "app"}))
    assert "s3cret" in sent[0]
    assert "s3cret" not in repr(attributes)
    assert "REDACTED" in str(attributes["url.query"])
    assert str(attributes["url.query"]).endswith("&t=app")


def test_only_the_redacted_fields_of_a_schema_class_are_hidden() -> None:
    find = ep.get("find", "/find", query=Search)
    query = Search(token=HIDDEN, t="app")
    [attributes], _ = _spans(_calling(_http([]), find, query=query))
    assert attributes["url.query"] == "token=REDACTED&t=app"


def test_a_union_of_structs_has_no_known_wire_keys_so_every_value_is_hidden() -> None:
    either = S.Union(struct({"token": SECRET}), struct({"page": S.String}))
    find = ep.get("find", "/find", query=either)
    [attributes], _ = _spans(_calling(_http([]), find, query={"token": HIDDEN}))
    assert attributes["url.query"] == "token=REDACTED"


def test_params_declared_in_redacted_names_are_hidden_in_client_spans_too() -> None:
    get = ep.get("get", "/p/:token/:id", params=struct({"token": S.String, "id": S.String}))
    get = get.annotate(RedactedNames, {"params": ["token"]})
    params = {"token": "s3cret", "id": "7"}
    [attributes], _ = _spans(_calling(_http([]), get, params=params))
    assert attributes["url.full"] == "http://test/p/REDACTED/7"
    assert attributes["url.path"] == "/p/REDACTED/7"


_PARTS: dict[str, Any] = {
    "params": struct({"token": SECRET, "id": S.String}),
    "query": struct({"q": SECRET}),
    "headers": struct({"x-token": SECRET, "x-page": S.String}),
}
_VALUES: dict[str, Any] = {
    "params": {"token": HIDDEN, "id": "7"},
    "query": {"q": HIDDEN},
    "headers": {"x-token": HIDDEN, "x-page": "1"},
}


def test_a_response_and_its_request_stay_redacted_after_the_call() -> None:
    get = ep.get("get", "/p/:token/:id", **_PARTS)
    got = fx.run_blocking(effect.gen(_calling(_http([]), get, **_VALUES)))
    assert isinstance(got, HttpClientResponse)
    # The values themselves are the ones sent.
    assert got.request.url == "http://test/p/s3cret/7"
    assert got.request.headers["x-token"] == "s3cret"
    for shown in (got, got.request, got.to_json(), got.request.to_json()):
        assert "s3cret" not in repr(shown)
        assert "http://test/p/REDACTED/7" in repr(shown)


@pytest.mark.parametrize("base_url", ["http://test", None], ids=["status", "invalid-url"])
def test_an_error_shows_no_redacted_value_in_any_of_its_texts(base_url: str | None) -> None:
    api, group = _group(ep.get("get", "/p/:token/:id", **_PARTS))
    boom = _http([], lambda request: response.make(request, "boom", status=500))

    def program() -> Any:
        made = yield from client.make_with(api, http_client=boom, base_url=base_url)
        return (yield from get_group(made, group).method("get")(**_VALUES))

    with pytest.raises(HttpClientError) as raised:
        fx.run_blocking(effect.gen(program))
    error = raised.value
    assert (base_url is None) == isinstance(error.reason, InvalidUrlError)
    texts = [str(error), repr(error), repr(error.reason), repr(error.to_json()), repr(error.cause)]
    # The chained cause is printed too: an invalid URL's names the URL.
    texts.append("".join(traceback.format_exception(error, limit=0)))
    for text in texts:
        assert "s3cret" not in text
    assert "/p/REDACTED/7" in str(error)
    assert "/p/REDACTED/7" in repr(error)


@pytest.mark.parametrize("renamed", [False, True], ids=["known-keys", "unknown-keys"])
def test_a_redirect_to_another_origin_still_carries_the_headers_it_carried(renamed: bool) -> None:
    """Hiding a header from spans does not change what is sent."""
    headers: Any = struct({"token": SECRET, "x-page": S.String})
    if renamed:
        headers = headers.pipe(S.encode_keys({"token": "x-token"}))
    else:
        headers = struct({"x-token": SECRET, "x-page": S.String})
    seen: list[HttpClientRequest] = []

    def answer(request: HttpClientRequest) -> HttpClientResponse:
        seen.append(request)
        if len(seen) > 1:
            return response.make(request, status=204)
        return response.make(request, status=302, headers={"location": "http://other/"})

    get = ep.get("get", "/get", headers=headers)
    given = {"token" if renamed else "x-token": HIDDEN, "x-page": "1"}
    http = _http([], answer).follow_redirects()
    [first, second], _ = _spans(_calling(http, get, headers=given))
    assert [r.headers.get("x-token") for r in seen] == ["s3cret", "s3cret"]
    assert [r.headers.get("x-page") for r in seen] == ["1", "1"]
    assert first["http.request.header.x-token"] == "<redacted>"
    assert second["http.request.header.x-token"] == "<redacted>"


def test_an_in_memory_handlers_own_requests_are_not_the_calling_endpoints() -> None:
    """The caller's hidden path is of the request the handler answers, not of those it sends."""
    get = ep.get("get", "/p/:token", params=struct({"token": SECRET}), success=S.String)
    api, group = _group(get)
    http = _http([])

    def handle(_: Any) -> Any:
        sending = HttpClient().flat_map(lambda c: c.get("http://other/health"))
        return sending.map(lambda r: repr(r.request))

    live = builder.group(api, group, lambda h: h.handle(get)(handle))

    def program() -> Any:
        made = yield from api_test.groups(api, [group])
        return (yield from get_group(made, group).method("get")(params={"token": HIDDEN}))

    provided = live.pipe(layer.provide_merge(layer.succeed(HttpClient, http)))
    shown = fx.run_blocking(
        scoped(effect.gen(program))
        .pipe(fx.provide(provided))
        .pipe(fx.provide(server.layer_services))
    )
    assert "http://other/health" in shown


# --- the server ----------------------------------------------------------------------


def _answer(app: Any, web: WebRequest) -> tuple[int, str, str]:
    """What ``app`` answers ``web`` with (status and body), and all that was logged."""
    logged: list[str] = []
    recorder = Logger.make(lambda options: logged.append(logger.format_json.log(options)))
    services: Any = layer.merge(server.layer_services, logger.layer([recorder]))

    async def main() -> tuple[int, str]:
        made = router.to_web_handler(
            app.pipe(layer.provide_merge(services)), middleware=decompression()
        )
        try:
            answered = await made.handler(web, Context.empty())
            return answered.status, await answered.text()
        finally:
            await made.dispose()

    status, text = asyncio.run(main())
    return status, text, "\n".join(logged)


def _build(handle: Callable[[Any], Any], *, compressed: bool = False) -> tuple[int, str, str]:
    """``_answer`` of an endpoint handled by ``handle`` to a request full of secrets."""
    build = ep.post(
        "build",
        "/build/:token",
        params=struct({"token": SECRET}),
        query=struct({"remote": SECRET, "t": S.String}),
        headers=struct({"x-token": SECRET}),
        payload=struct({"n": S.Finite}),
        success=S.String,
    )
    api, group = _group(build)
    web = WebRequest(
        "http://localhost/build/s3cret?remote=s3cret&t=app",
        method="POST",
        headers={
            "content-type": "application/json",
            "x-token": "s3cret",
            **({"content-encoding": "gzip"} if compressed else {}),
        },
        body=gzip.compress(b'{"n":1}') if compressed else b'{"n":1}',
    )
    live = builder.group(api, group, lambda h: h.handle(build)(handle))
    return _answer(api_layer(api, live), web)


def test_a_server_errors_message_hides_the_redacted_path_param() -> None:
    def handle(_: Any) -> Any:
        return HttpServerRequest().flat_map(lambda request: request.upgrade_with()).or_die()

    status, _, logged = _build(handle)
    assert status == 400
    assert "RequestParseError (POST /build/REDACTED)" in logged
    assert "s3cret" not in logged


@pytest.mark.parametrize("compressed", [False, True], ids=["plain", "decompressed"])
def test_a_request_a_handler_logs_hides_the_redacted_values(compressed: bool) -> None:
    def handle(_: Any) -> Any:
        return HttpServerRequest().flat_map(
            lambda request: fx.log("handling", request, repr(request)).and_then(
                effect.succeed("ok")
            )
        )

    status, _, logged = _build(handle, compressed=compressed)
    assert status == 200
    assert logged.count("/build/REDACTED?remote=REDACTED&t=app") == 2
    assert "s3cret" not in logged


def test_the_error_of_a_value_that_does_not_decode_does_not_show_it() -> None:
    short = S.RedactedFromValue(S.String.check(S.is_min_length(10)))
    get = ep.get("get", "/p/:token", params=struct({"token": short}), success=S.String)
    api, group = _group(get)
    live = builder.group(api, group, lambda h: h.handle(get)(lambda _: effect.succeed("ok")))
    app = builder.layer(api, schema_error_details=True).pipe(layer.provide(live))
    status, text, logged = _answer(app, WebRequest("http://localhost/p/s3cret"))
    assert status == 400
    assert "at least 10" in text
    assert "s3cret" not in text + logged
