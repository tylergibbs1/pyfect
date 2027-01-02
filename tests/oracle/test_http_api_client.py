"""Ports of Effect's ``httpapi/HttpApiClient.test.ts``, every title. Each
test's docstring is the Effect test title, prefixed by its ``describe``
blocks.

``builder.users.getUser(...)`` is ``urls(endpoint, ...)``: pyfect's URL
builder takes the endpoint value, and only ``params`` and ``query`` (a
TypeScript object type lets the whole request through). Effect's
``String(exit)`` is ``_messages``: the failures' messages and their causes.
JavaScript has ``__proto__`` keys; the ``__proto__`` titles check such
identifiers are plain names here.
"""

# pyright: reportUnknownLambdaType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

import re
from collections.abc import Callable, Mapping
from typing import Any

import pytest

import pyfect as fx
from pyfect import cause, effect, redacted, stream
from pyfect import schema as S
from pyfect._core import Effect
from pyfect.encoding import sse
from pyfect.exit import Exit, Failure, Success
from pyfect.http import body as http_body
from pyfect.http import response
from pyfect.http.client import (
    HttpClient,
    HttpClientService,
    SpanNameGenerator,
    TracerHeaderFilter,
)
from pyfect.http.client import make as make_http_client
from pyfect.http.error import DecodeError, HttpClientError, InvalidUrlError, StatusCodeError
from pyfect.http.request import HttpClientRequest
from pyfect.http.response import HttpClientResponse
from pyfect.http_api import client, get_group
from pyfect.http_api import endpoint as ep
from pyfect.http_api import schema as api_schema
from pyfect.http_api.api import (
    ErrorParseOptions,
    HeadersParseOptions,
    HttpApi,
    ParamsParseOptions,
    ParseOptions,
    PayloadParseOptions,
    QueryParseOptions,
    RedactedNames,
    SuccessParseOptions,
)
from pyfect.http_api.group import HttpApiGroup
from pyfect.http_api.middleware import ClientMiddlewareOptions, HttpApiMiddleware, layer_client
from pyfect.schema import SchemaError
from pyfect.schema import transformation as T
from pyfect.scope import scoped
from pyfect.stream import Stream
from pyfect.testing import TestClock, adjust
from pyfect.tracer import NativeSpan, SpanRequest, Tracer

from ._http_api import struct

_GET_USER = ep.get(
    "getUser",
    "/users/:id",
    params=struct({"id": S.Finite}),
    query=struct({"page": S.Finite, "tags": S.Array(S.Finite)}),
)
_HEALTH = ep.get("health", "/health")
_API = HttpApi.make("Api").add(HttpApiGroup.make("users").add(_GET_USER, _HEALTH))


def _endpoint(api: Any, group: str, identifier: str) -> Any:
    return api.groups[group].endpoints[identifier]


def test_url_builder_builds_urls_using_endpoint_schemas() -> None:
    """HttpApiClient / urlBuilder / builds urls using endpoint schemas"""
    urls = client.url_builder(_API, base_url="https://api.example.com")
    url = urls(
        _endpoint(_API, "users", "getUser"),
        params={"id": 123},
        query={"page": 1, "tags": [1, 2]},
    )
    assert url == "https://api.example.com/users/123?page=1&tags=1&tags=2"


def test_url_builder_preserves_a_base_url_pathname() -> None:
    """HttpApiClient / urlBuilder / preserves a base URL pathname"""
    urls = client.url_builder(_API, base_url="https://api.example.com/v1")
    assert urls(_endpoint(_API, "users", "health")) == "https://api.example.com/v1/health"


def test_url_builder_encodes_path_parameters() -> None:
    """HttpApiClient / urlBuilder / encodes path parameters"""
    list_resources = ep.get(
        "listResources",
        "/state/stacks/:stack/stages/:stage/resources",
        params=struct({"stack": S.String, "stage": S.String}),
    )
    api = HttpApi.make("Api").add(HttpApiGroup.make("stacks").add(list_resources))
    urls = client.url_builder(api, base_url="https://api.example.com")
    url = urls(
        _endpoint(api, "stacks", "listResources"),
        params={"stack": "a/b", "stage": "prod/blue"},
    )
    assert url == "https://api.example.com/state/stacks/a%2Fb/stages/prod%2Fblue/resources"


def test_url_builder_omits_missing_optional_path_parameters() -> None:
    """HttpApiClient / urlBuilder / omits missing optional path parameters"""
    download = ep.get(
        "download", "/files/:path?", params=struct({"path": S.String}, optional=["path"])
    )
    api = HttpApi.make("Api").add(HttpApiGroup.make("files").add(download))
    urls = client.url_builder(api, base_url="https://api.example.com")
    endpoint = _endpoint(api, "files", "download")
    assert urls(endpoint, params={}) == "https://api.example.com/files"
    assert urls(endpoint, params={"path": "a/b"}) == "https://api.example.com/files/a%2Fb"


def test_url_builder_returns_relative_urls_when_base_url_is_omitted() -> None:
    """HttpApiClient / urlBuilder / returns relative urls when baseUrl is omitted"""
    assert client.url_builder(_API)(_endpoint(_API, "users", "health")) == "/health"


def test_url_builder_supports_top_level_endpoints() -> None:
    """HttpApiClient / urlBuilder / supports top-level endpoints"""
    api = (
        HttpApi.make("Api")
        .add(HttpApiGroup.make("top", top_level=True).add(ep.get("health", "/health")))
        .prefix("/v1")
    )
    urls = client.url_builder(api, base_url="https://api.example.com")
    assert urls(_endpoint(api, "top", "health")) == "https://api.example.com/v1/health"


def test_url_builder_stores_proto_identifiers_as_own_properties() -> None:
    """HttpApiClient / urlBuilder / stores __proto__ identifiers as own properties"""
    api = HttpApi.make("Api").add(HttpApiGroup.make("__proto__").add(ep.get("__proto__", "/proto")))
    assert client.url_builder(api)(_endpoint(api, "__proto__", "__proto__")) == "/proto"


# --- making a client of a canned response ---------------------------------------------

_STREAM_ERROR = struct({"reason": S.String})
_FAILURE_SCHEMA = S.from_json_string(S.to_codec_json(S.Cause(_STREAM_ERROR, S.Defect())))
_EVENTS = struct({"event": S.String, "data": S.String})
_PERSON = struct({"firstName": S.String, "lastName": S.String})
_SSE = {"content-type": "text/event-stream"}


class EndpointError(S.TaggedError, annotations={"http_api_status": 400}):
    message: str


_STREAMING_API = HttpApi.make("StreamingApi").add(
    HttpApiGroup.make("test").add(
        ep.get(
            "events",
            "/events",
            success=api_schema.StreamSse(events=_EVENTS, error=_STREAM_ERROR),
            error=EndpointError,
        ),
        ep.get("download", "/download", success=api_schema.StreamUint8Array(), error=EndpointError),
    )
)
_SSE_API = HttpApi.make("SseApi").add(
    HttpApiGroup.make("test").add(
        ep.get("events", "/events", success=api_schema.StreamSse(data=_PERSON, error=_STREAM_ERROR))
    )
)


def _chunks(*chunks: str | bytes) -> Stream[bytes]:
    return stream.from_iterable([c.encode() if isinstance(c, str) else c for c in chunks])


type _Body = str | bytes | Stream[bytes] | None


def _responding(
    body: _Body | Callable[[], _Body] = None,
    *,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
    sent: list[tuple[HttpClientRequest, str]] | None = None,
) -> HttpClientService[Any]:
    """An HTTP client answering every request with this response (Effect's
    ``clientFromResponse``), recording each request and its URL in ``sent``."""

    def send(request: HttpClientRequest, url: fx.Url, *_: Any) -> Effect[HttpClientResponse]:
        def answer() -> HttpClientResponse:
            if sent is not None:
                sent.append((request, url.href))
            made = body() if callable(body) else body
            data = made.encode() if isinstance(made, str) else made
            return response.make(request, data, status=status, headers=headers)

        return effect.sync(answer)

    return make_http_client(send)


def _run(program: Effect[Any, Any]) -> Any:
    return fx.run_blocking(scoped(program))


def _exit(api: Any, http: HttpClientService[Any], use: Any) -> Exit[Any, Any]:
    """The exit of ``use`` on the test group of ``api``'s client over ``http``."""

    def program() -> Any:
        c = yield from client.make_with(api, http_client=http, base_url="http://test")
        return (yield from use(get_group(c, api.groups["test"])))

    return _run(effect.gen(program).exit())


def _collect(method: Any, **request: Any) -> Effect[Any, Any]:
    return method(**request).flat_map(lambda s: s.run_collect().map(list))


def _messages(exit_: Exit[Any, Any]) -> str:
    """The messages of the exit's failures and the errors that caused them
    (what Effect's ``String(exit)`` shows)."""
    assert isinstance(exit_, Failure), exit_
    messages: list[str] = []
    for failure in exit_.cause.failures:
        error: object = failure
        while isinstance(error, BaseException):
            messages.append(str(error))
            error = getattr(error, "cause", None) or error.__cause__
    return "\n".join(messages)


def _failure(exit_: Exit[Any, Any]) -> BaseException | object:
    assert isinstance(exit_, Failure), exit_
    return exit_.cause.squash()


def test_strict_events_mode_decoding_omits_an_absent_event_id() -> None:
    """HttpApiClient / ParseOptions / strict events-mode decoding omits an absent event ID"""
    api = _STREAMING_API.annotate(ParseOptions, {"on_excess_property": "error"})

    def decode(wire: str) -> Exit[Any, Any]:
        return _exit(api, _responding(_chunks(wire)), lambda g: _collect(g.method("events")))

    error = _failure(decode("id: 1\nevent: person\ndata: hello\n\n"))
    assert isinstance(error, SchemaError)
    assert '["id"]' in str(error)
    assert decode("event: person\ndata: hello\n\n") == Success(
        [{"event": "person", "data": "hello"}]
    )


def test_strict_sse_decoding_accepts_valid_user_data_and_framework_event_metadata() -> None:
    """HttpApiClient / ParseOptions / strict SSE decoding accepts valid user data and framework event metadata"""  # noqa: E501
    wire = 'id: 1\nevent: person\ndata: {"firstName":"Ada","lastName":"Lovelace"}\n\n'
    exit_ = _exit(
        _SSE_API.annotate(ParseOptions, {"on_excess_property": "error"}),
        _responding(_chunks(wire), headers=_SSE),
        lambda g: _collect(g.method("events")),
    )
    assert exit_ == Success([{"firstName": "Ada", "lastName": "Lovelace"}])


def test_strict_sse_decoding_preserves_reserved_failure_causes() -> None:
    """HttpApiClient / ParseOptions / strict SSE decoding preserves reserved failure causes"""
    expected = cause.fail({"reason": "boom"})
    data = S.encode_sync(_FAILURE_SCHEMA)(expected)
    wire = sse.write(sse.Event(data=data, event="effect/http-api/stream/failure"))
    exit_ = _exit(
        _SSE_API.annotate(ParseOptions, {"on_excess_property": "error"}),
        _responding(_chunks(wire), headers=_SSE),
        lambda g: _collect(g.method("events")),
    )
    assert isinstance(exit_, Failure)
    assert not isinstance(exit_.cause.squash(), SchemaError)
    assert exit_.cause == expected


def test_strict_sse_decoding_rejects_excess_properties_in_user_event_data() -> None:
    """HttpApiClient / ParseOptions / strict SSE decoding rejects excess properties in user event data"""  # noqa: E501
    wire = 'data: {"firstName":"Ada","lastName":"Lovelace","extra":true}\n\n'
    error = _failure(
        _exit(
            _SSE_API.annotate(ParseOptions, {"on_excess_property": "error"}),
            _responding(_chunks(wire), headers=_SSE),
            lambda g: _collect(g.method("events")),
        )
    )
    assert isinstance(error, SchemaError)
    message = str(error)
    assert "Expected no excess property" in message
    assert '["data"]["extra"]' in message
    assert '["_tag"]' not in message


def test_client_payload_encoding_collects_all_issues() -> None:
    """HttpApiClient / ParseOptions / client payload encoding collects all issues"""
    api = (
        HttpApi.make("Api")
        .add(HttpApiGroup.make("test").add(ep.post("create", "/users", payload=_PERSON)))
        .annotate(ParseOptions, {"errors": "all"})
    )
    sent: list[tuple[HttpClientRequest, str]] = []
    error = _failure(
        _exit(api, _responding(status=204, sent=sent), lambda g: g.method("create")(payload={}))
    )
    assert sent == []
    assert isinstance(error, SchemaError)
    assert "firstName" in str(error)
    assert "lastName" in str(error)


def test_client_response_decoding_collects_all_issues() -> None:
    """HttpApiClient / ParseOptions / client response decoding collects all issues"""
    api = (
        HttpApi.make("Api")
        .add(HttpApiGroup.make("test").add(ep.get("get", "/users", success=_PERSON)))
        .annotate(ParseOptions, {"errors": "all"})
    )
    http = _responding("{}", headers={"content-type": "application/json"})
    error = _failure(_exit(api, http, lambda g: g.method("get")()))
    assert isinstance(error, SchemaError)
    assert "firstName" in str(error)
    assert "lastName" in str(error)


def test_url_builder_uses_group_options_over_api_options() -> None:
    """HttpApiClient / ParseOptions / urlBuilder uses group options over API options"""
    group = (
        HttpApiGroup.make("users")
        .add(ep.get("get", "/users", query=_PERSON))
        .annotate(ParseOptions, {"errors": "all"})
    )
    api = HttpApi.make("Api").add(group).annotate(ParseOptions, {"errors": "first"})
    with pytest.raises(SchemaError, match=r"firstName[\s\S]*lastName"):
        client.url_builder(api)(group.endpoints["get"], query={})


def _api(*endpoints: Any) -> Any:
    return HttpApi.make("Api").add(HttpApiGroup.make("test").add(*endpoints))


def _bytes(exit_: Exit[Any, Any]) -> Any:
    assert isinstance(exit_, Success), exit_
    return [bytes(chunk) for chunk in exit_.value]


def test_streaming_decodes_stream_sse_events_incrementally() -> None:
    """HttpApiClient / streaming responses / decodes StreamSse events incrementally"""
    body = _chunks("event: first\ndata: one\n\n", "event: second\ndata: two\n\n").concat(
        stream.never
    )
    exit_ = _exit(
        _STREAMING_API,
        _responding(body),
        lambda g: g.method("events")().flat_map(lambda s: s.take(1).run_collect().map(list)),
    )
    assert exit_ == Success([{"event": "first", "data": "one"}])


def test_streaming_keeps_per_call_sse_decode_options_isolated() -> None:
    """HttpApiClient / streaming responses / keeps per-call SSE decode options isolated"""

    def use(g: Any) -> Any:
        def run() -> Any:
            limited = yield from g.method("events")(sse_options={"max_event_size": 4})
            default = yield from g.method("events")()
            error = yield from limited.run_collect().flip()
            events = yield from default.run_collect()
            return error, list(events)

        return effect.gen(run)

    exit_ = _exit(_STREAMING_API, _responding(lambda: _chunks("data: ", "hello\n\n")), use)
    assert isinstance(exit_, Success), exit_
    error, events = exit_.value
    assert isinstance(error, sse.SseError)
    assert isinstance(error.reason, sse.EventTooLarge)
    assert error.reason.max_event_size == 4
    assert events == [{"event": "message", "data": "hello"}]


def test_streaming_keeps_stream_sse_parser_state_isolated_between_responses() -> None:
    """HttpApiClient / streaming responses / keeps StreamSse parser state isolated between responses"""  # noqa: E501
    bodies = iter(["event: first\ndata: one\n\n", "event: second\ndata: two\n\n"])
    events = _collect_twice(_STREAMING_API, _responding(lambda: _chunks(next(bodies))), "events")
    assert events == ([{"event": "first", "data": "one"}], [{"event": "second", "data": "two"}])


def _collect_twice(api: Any, http: HttpClientService[Any], name: str) -> Any:
    exit_ = _exit(api, http, lambda g: _collect(g.method(name)).zip(_collect(g.method(name))))
    assert isinstance(exit_, Success), exit_
    return exit_.value


def test_streaming_decodes_stream_sse_reserved_failure_events_as_full_causes() -> None:
    """HttpApiClient / streaming responses / decodes StreamSse reserved failure events as full causes"""  # noqa: E501
    expected = cause.fail({"reason": "boom"})
    data = S.encode_sync(_FAILURE_SCHEMA)(expected)
    wire = sse.write(sse.Event(data=data, event="effect/http-api/stream/failure"))
    exit_ = _exit(
        _STREAMING_API, _responding(_chunks(wire)), lambda g: _collect(g.method("events"))
    )
    assert isinstance(exit_, Failure)
    assert exit_.cause == expected


def test_streaming_emits_stream_sse_reserved_names_with_non_cause_data_as_user_events() -> None:
    """HttpApiClient / streaming responses / emits StreamSse reserved names with non-Cause data as user events"""  # noqa: E501
    wire = sse.write(sse.Event(data="not-json", event="effect/http-api/stream/failure"))
    exit_ = _exit(
        _STREAMING_API, _responding(_chunks(wire)), lambda g: _collect(g.method("events"))
    )
    assert exit_ == Success([{"event": "effect/http-api/stream/failure", "data": "not-json"}])


def test_streaming_returns_stream_uint8_array_response_bytes_incrementally() -> None:
    """HttpApiClient / streaming responses / returns StreamUint8Array response bytes incrementally"""  # noqa: E501
    body = _chunks(bytes([1, 2]), bytes([3])).concat(stream.never)
    exit_ = _exit(
        _STREAMING_API,
        _responding(body),
        lambda g: g.method("download")().flat_map(lambda s: s.take(1).run_collect()),
    )
    assert _bytes(exit_) == [bytes([1, 2])]


def test_streaming_decodes_with_headers_stream_uint8_array_bodies_and_headers() -> None:
    """HttpApiClient / streaming responses / decodes WithHeaders StreamUint8Array bodies and headers"""  # noqa: E501
    api = _api(
        ep.get(
            "download",
            "/download",
            success=api_schema.WithHeaders(
                api_schema.StreamUint8Array(), struct({"x-count": S.Int})
            ),
        )
    )
    http = _responding(_chunks(bytes([1, 2]), bytes([3])), headers={"x-count": "2"})

    def use(g: Any) -> Any:
        return g.method("download")().flat_map(
            lambda v: v.body.take(1).run_collect().map(lambda c: (v.headers, [bytes(x) for x in c]))
        )

    assert _exit(api, http, use) == Success(({"x-count": 2}, [bytes([1, 2])]))


def test_streaming_decodes_with_headers_stream_sse_bodies_and_headers() -> None:
    """HttpApiClient / streaming responses / decodes WithHeaders StreamSse bodies and headers"""
    api = _api(
        ep.get(
            "events",
            "/events",
            success=api_schema.WithHeaders(
                api_schema.StreamSse(data=struct({"text": S.String}), error=_STREAM_ERROR),
                struct({"x-count": S.Int}),
            ),
        )
    )
    http = _responding(_chunks('data: {"text":"hello"}\n\n'), headers={**_SSE, "x-count": "1"})

    def use(g: Any) -> Any:
        return g.method("events")().flat_map(
            lambda v: v.body.run_collect().map(lambda e: (v.headers, list(e)))
        )

    assert _exit(api, http, use) == Success(({"x-count": 1}, [{"text": "hello"}]))


def test_streaming_fails_invalid_with_headers_stream_headers_before_returning_the_body() -> None:
    """HttpApiClient / streaming responses / fails invalid WithHeaders stream headers before returning the body"""  # noqa: E501
    api = _api(
        ep.get(
            "download",
            "/download",
            success=api_schema.WithHeaders(
                api_schema.StreamUint8Array(), struct({"x-count": S.Int})
            ),
        )
    )
    http = _responding(_chunks(bytes([1])), headers={"x-count": "invalid"})
    assert isinstance(_failure(_exit(api, http, lambda g: g.method("download")())), SchemaError)


def test_streaming_forwards_sse_options_through_mixed_with_headers_content_type_selection() -> None:
    """HttpApiClient / streaming responses / forwards SSE options through mixed WithHeaders content-type selection"""  # noqa: E501
    api = _api(
        ep.get(
            "chat",
            "/chat",
            success=(
                struct({"message": S.String}),
                api_schema.WithHeaders(
                    api_schema.StreamSse(data=struct({"text": S.String})),
                    struct({"x-count": S.Int}),
                ),
            ),
        )
    )
    http = _responding(
        lambda: _chunks("data: ", '{"text":"hello"}\n\n'),
        headers={"content-type": "text/event-stream; charset=utf-8", "x-count": "1"},
    )

    def use(g: Any) -> Any:
        def run() -> Any:
            value = yield from g.method("chat")(sse_options={"max_event_size": 4})
            assert isinstance(value, api_schema.WithHeadersValue)
            error = yield from value.body.run_collect().flip()
            default = yield from g.method("chat")()
            assert isinstance(default, api_schema.WithHeadersValue)
            events = yield from default.body.run_collect()
            return value.headers, error, default.headers, list(events)

        return effect.gen(run)

    exit_ = _exit(api, http, use)
    assert isinstance(exit_, Success), exit_
    headers, error, default_headers, events = exit_.value
    assert headers == {"x-count": 1}
    assert isinstance(error, sse.SseError)
    assert isinstance(error.reason, sse.EventTooLarge)
    assert error.reason.max_event_size == 4
    assert default_headers == {"x-count": 1}
    assert events == [{"text": "hello"}]


_ANNOTATED_STREAMING_API = HttpApi.make("AnnotatedStreamingApi").add(
    HttpApiGroup.make("test").add(
        ep.get(
            "events",
            "/events",
            success=api_schema.status(202)(
                api_schema.StreamSse(events=_EVENTS, error=_STREAM_ERROR)
            ),
        ),
        ep.get(
            "download", "/download", success=api_schema.status(206)(api_schema.StreamUint8Array())
        ),
    )
)


def test_streaming_decodes_stream_sse_successes_at_the_annotated_status() -> None:
    """HttpApiClient / streaming responses / decodes StreamSse successes at the annotated status"""
    http = _responding(_chunks("event: annotated\ndata: ok\n\n"), status=202)
    exit_ = _exit(_ANNOTATED_STREAMING_API, http, lambda g: _collect(g.method("events")))
    assert exit_ == Success([{"event": "annotated", "data": "ok"}])


def test_streaming_decodes_stream_uint8_array_successes_at_the_annotated_status() -> None:
    """HttpApiClient / streaming responses / decodes StreamUint8Array successes at the annotated status"""  # noqa: E501
    http = _responding(_chunks(bytes([4, 5])), status=206)
    exit_ = _exit(_ANNOTATED_STREAMING_API, http, lambda g: _collect(g.method("download")))
    assert _bytes(exit_) == [bytes([4, 5])]


def test_streaming_decodes_non_success_responses_through_endpoint_error_schemas() -> None:
    """HttpApiClient / streaming responses / decodes non-success responses through endpoint error schemas before returning a stream"""  # noqa: E501
    http = _responding(
        '{"_tag":"EndpointError","message":"bad request"}',
        status=400,
        headers={"content-type": "application/json"},
    )
    exit_ = _exit(_STREAMING_API, http, lambda g: g.method("events")().flip())
    assert exit_ == Success(EndpointError(message="bad request"))


def test_streaming_preserves_response_only_raw_response_stream_access() -> None:
    """HttpApiClient / streaming responses / preserves response-only raw response stream access"""
    http = _responding(_chunks(bytes([1]), bytes([2, 3])))
    exit_ = _exit(
        _STREAMING_API,
        http,
        lambda g: g.method("download").response_only().flat_map(lambda r: r.stream.run_collect()),
    )
    assert _bytes(exit_) == [bytes([1]), bytes([2, 3])]


_MIXED_SUCCESS_API = HttpApi.make("MixedSuccessApi").add(
    HttpApiGroup.make("test").add(
        ep.get(
            "chat",
            "/chat",
            success=(
                struct({"message": S.String}),
                api_schema.StreamSse(data=struct({"text": S.String}), error=_STREAM_ERROR),
            ),
        )
    )
)


def test_streaming_selects_a_buffered_response_by_content_type() -> None:
    """HttpApiClient / streaming responses / selects a buffered response by content type when a stream uses the same status"""  # noqa: E501
    http = _responding('{"message":"done"}', headers={"content-type": "application/json"})
    assert _exit(_MIXED_SUCCESS_API, http, lambda g: g.method("chat")()) == Success(
        {"message": "done"}
    )


def test_streaming_selects_a_stream_response_by_content_type() -> None:
    """HttpApiClient / streaming responses / selects a stream response by content type when buffered success uses the same status"""  # noqa: E501
    http = _responding(
        _chunks('event: token\ndata: {"text":"hello"}\n\n'),
        headers={"content-type": "text/event-stream; charset=utf-8"},
    )

    def use(g: Any) -> Any:
        def run() -> Any:
            value = yield from g.method("chat")()
            assert isinstance(value, Stream)
            return list((yield from value.run_collect()))

        return effect.gen(run)

    assert _exit(_MIXED_SUCCESS_API, http, use) == Success([{"text": "hello"}])


_ITEM = struct({"text": S.String})
_NDJSON_API = HttpApi.make("NdjsonApi").add(
    HttpApiGroup.make("test").add(
        ep.get("items", "/items", success=api_schema.StreamNdjson(_ITEM)),
        ep.get("limited", "/limited", success=api_schema.StreamNdjson(_ITEM, max_element_bytes=13)),
    )
)


def _until_failure(name: str, body: str) -> tuple[list[Any], object]:
    http = _responding(_chunks(body), headers={"content-type": "application/x-ndjson"})
    delivered: list[Any] = []

    def use(g: Any) -> Any:
        return g.method(name)().flat_map(
            lambda s: s.run_for_each(
                lambda item: effect.sync(lambda: delivered.append(item))
            ).flip()
        )

    exit_ = _exit(_NDJSON_API, http, use)
    assert isinstance(exit_, Success), exit_
    return delivered, exit_.value


def test_ndjson_fails_with_a_schema_error_on_malformed_json_after_earlier_lines() -> None:
    """HttpApiClient / StreamNdjson responses / fails with a SchemaError on malformed JSON after delivering the earlier lines"""  # noqa: E501
    delivered, error = _until_failure("items", '{"text":"a"}\nnope\n{"text":"c"}\n')
    assert delivered == [{"text": "a"}]
    assert isinstance(error, SchemaError)


def test_ndjson_fails_with_a_decode_error_when_a_line_exceeds_max_element_bytes() -> None:
    """HttpApiClient / StreamNdjson responses / fails with a DecodeError when a line exceeds maxElementBytes in UTF-8 bytes"""  # noqa: E501
    delivered, error = _until_failure("limited", '{"text":"é"}\r\n{"text":"éé"}\n{"text":"a"}\n')
    assert delivered == [{"text": "é"}]
    assert isinstance(error, HttpClientError)
    assert isinstance(error.reason, DecodeError)


_JSON_ERROR = api_schema.status(400)(struct({"_tag": S.Literal("JsonError"), "message": S.String}))
_TEXT_ERROR = api_schema.status(400)(S.String.pipe(api_schema.as_text()))
_NO_CONTENT_ERROR = api_schema.status(400)(
    api_schema.as_no_content(S.Literal("NoContentError"), decode=lambda: "NoContentError")
)
_FIRST_JSON_ERROR = api_schema.status(400)(
    api_schema.as_json(content_type="Application/Problem+JSON")(
        struct({"_tag": S.Literal("FirstJsonError"), "code": S.Number})
    )
)
_SECOND_JSON_ERROR = api_schema.status(400)(
    api_schema.as_json(content_type="application/problem+json; charset=utf-8")(
        struct({"_tag": S.Literal("SecondJsonError"), "message": S.String})
    )
)
_ERROR_CONTENT_TYPE_API = _api(
    ep.get("textFirst", "/text-first", error=(_TEXT_ERROR, _JSON_ERROR)),
    ep.get("jsonFirst", "/json-first", error=(_JSON_ERROR, _TEXT_ERROR)),
    ep.get("noContent", "/no-content", error=(_NO_CONTENT_ERROR, _TEXT_ERROR)),
    ep.get("equivalentJson", "/equivalent-json", error=(_FIRST_JSON_ERROR, _SECOND_JSON_ERROR)),
)


def _flip(name: str, http: HttpClientService[Any]) -> object:
    exit_ = _exit(_ERROR_CONTENT_TYPE_API, http, lambda g: g.method(name)().flip())
    assert isinstance(exit_, Success), exit_
    return exit_.value


@pytest.mark.parametrize("name", ["textFirst", "jsonFirst"])
def test_errors_select_schemas_by_normalized_content_type(name: str) -> None:
    """HttpApiClient / error responses / selects schemas by normalized content type regardless of declaration order"""  # noqa: E501
    json_http = _responding(
        '{"_tag":"JsonError","message":"bad request"}',
        status=400,
        headers={"content-type": "Application/JSON; charset=utf-8"},
    )
    assert _flip(name, json_http) == {"_tag": "JsonError", "message": "bad request"}
    text_http = _responding("bad request", status=400, headers={"content-type": "text/plain"})
    assert _flip(name, text_http) == "bad request"


def test_errors_report_unsupported_error_response_content_types() -> None:
    """HttpApiClient / error responses / reports unsupported error response content types"""
    http = _responding("<error />", status=400, headers={"content-type": "application/xml"})
    exit_ = _exit(_ERROR_CONTENT_TYPE_API, http, lambda g: g.method("textFirst")())
    assert isinstance(exit_, Failure)
    errors = [e for e in exit_.cause.failures if isinstance(e, HttpClientError)]
    assert any(isinstance(e.reason, StatusCodeError) for e in errors)
    decode = next(e.reason for e in errors if isinstance(e.reason, DecodeError))
    assert decode.description is not None
    assert "Unsupported response content-type" in decode.description


def _dying_decode() -> str:
    raise RuntimeError("decoder defect")


_DYING_ERROR = api_schema.status(400)(
    api_schema.as_no_content(S.Literal("NoContentError"), decode=_dying_decode)
)


def test_a_dying_error_decoder_keeps_the_status_error_a_failure() -> None:
    """Under Node: an error response whose decoder dies fails with
    ``Cause.combine`` of the ``StatusCodeError`` and the defect, which never
    elects: the status error stays a ``Fail`` beside the ``Die``."""
    api = _api(ep.get("noContent", "/no-content", error=_DYING_ERROR))
    exit_ = _exit(api, _responding(status=400), lambda g: g.method("noContent")())
    assert isinstance(exit_, Failure)
    first, second = exit_.cause.reasons
    assert isinstance(first, cause.Fail)
    assert isinstance(first.error, HttpClientError)
    assert isinstance(first.error.reason, StatusCodeError)
    assert isinstance(second, cause.Die)
    assert str(second.defect) == "decoder defect"


def test_errors_decode_no_content_errors_without_a_content_type_header() -> None:
    """HttpApiClient / error responses / decodes no-content errors without a content-type header"""
    assert _flip("noContent", _responding(status=400)) == "NoContentError"


def test_errors_describe_undeclared_statuses_in_the_decode_error() -> None:
    """HttpApiClient / error responses / describes undeclared statuses in the DecodeError"""
    http = _responding(
        '{"message":"valid but undeclared"}',
        status=418,
        headers={"content-type": "application/json"},
    )
    error = _flip("textFirst", http)
    assert isinstance(error, HttpClientError)
    assert isinstance(error.reason, DecodeError)
    assert error.reason.description == "undeclared status code"
    assert error.response is not None
    assert error.response.status == 418


def test_errors_group_schemas_by_normalized_declared_content_type() -> None:
    """HttpApiClient / error responses / groups schemas by normalized declared content type"""
    http = _responding(
        '{"_tag":"SecondJsonError","message":"bad request"}',
        status=400,
        headers={"content-type": "application/problem+json"},
    )
    assert _flip("equivalentJson", http) == {"_tag": "SecondJsonError", "message": "bad request"}


def test_decodes_single_value_form_response_arrays_with_headers_and_declared_errors() -> None:
    """HttpApiClient / decodes single-value form response arrays with headers and declared errors"""
    from pyfect.http import request as client_request

    form = api_schema.as_form_url_encoded()(
        struct({"tags": S.Array(S.String), "note": S.Array(S.String)})
    )
    group = HttpApiGroup.make("test").add(
        ep.get(
            "form",
            "/form",
            success=api_schema.WithHeaders(form, struct({"x-count": S.Int})),
            error=form.pipe(api_schema.status(400)),
        )
    )
    api = HttpApi.make("Api").add(group)
    decode = client.decode_response(api, group, group.endpoints["form"])

    def raw(status: int) -> HttpClientResponse:
        return response.make(
            client_request.get("http://test/form"),
            b"tags=a&note=x",
            status=status,
            headers={"content-type": "application/x-www-form-urlencoded", "x-count": "1"},
        )

    assert _run(decode(raw(200))) == api_schema.with_headers(
        {"tags": ("a",), "note": ("x",)}, {"x-count": 1}
    )
    assert _run(decode(raw(400)).flip()) == {"tags": ("a",), "note": ("x",)}


class _MissingFields(S.TaggedError, annotations={"http_api_status": 422}):
    missing: tuple[str, ...] = S.field(S.Array(S.String))


def test_decodes_a_declared_tagged_error_whose_form_array_arrives_as_one_key() -> None:
    """A declared ``S.TaggedError`` read from a form body decodes an array given as one key."""
    from pyfect.http import request as client_request

    group = HttpApiGroup.make("test").add(
        ep.get("form", "/form", error=_MissingFields.pipe(api_schema.as_form_url_encoded()))
    )
    api = HttpApi.make("Api").add(group)
    decode = client.decode_response(api, group, group.endpoints["form"])
    raw = response.make(
        client_request.get("http://test/form"),
        b"_tag=_MissingFields&missing=amount",
        status=422,
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert _run(decode(raw).flip()) == _MissingFields(missing=("amount",))


def test_decodes_form_urlencoded_responses() -> None:
    """HttpApiClient / decodes form-urlencoded responses"""
    api = _api(
        ep.get(
            "form", "/form", success=api_schema.as_form_url_encoded()(struct({"name": S.String}))
        )
    )
    http = _responding("name=Ada", headers={"content-type": "application/x-www-form-urlencoded"})
    assert _exit(api, http, lambda g: g.method("form")()) == Success({"name": "Ada"})


def test_response_headers_fail_response_decoding_when_a_declared_header_is_invalid() -> None:
    """HttpApiClient / response headers / fails response decoding when a declared header is invalid"""  # noqa: E501
    api = _api(
        ep.get(
            "created",
            "/created",
            success=api_schema.WithHeaders(struct({"id": S.Int}), struct({"x-count": S.Int})),
        )
    )

    def failure(body: str, count: str) -> object:
        http = _responding(body, headers={"content-type": "application/json", "x-count": count})
        return _failure(_exit(api, http, lambda g: g.method("created")()))

    assert isinstance(failure('{"id":"invalid"}', "1"), SchemaError)
    assert isinstance(failure('{"id":1}', "invalid"), SchemaError)


def _traced(program: Callable[[], Any]) -> NativeSpan:
    """The client span of ``program``, recorded with every header kept."""
    spans: list[NativeSpan] = []

    def make(request: SpanRequest) -> NativeSpan:
        span = NativeSpan(request)
        spans.append(span)
        return span

    _run(
        effect.gen(program)
        .with_tracer(Tracer(make))
        .pipe(fx.provide_service(TracerHeaderFilter, lambda _name, _phase: True))
    )
    (span,) = spans
    return span


def test_redacted_names_redacts_declared_query_and_header_names_in_client_spans() -> None:
    """HttpApiClient / RedactedNames / redacts declared query and header names in client spans,
    including nested keys"""
    build = ep.post(
        "build",
        "/build",
        query=struct(
            {"buildargs": S.Record(S.String, S.String), "remote": S.String, "t": S.String}
        ),
        headers=struct(
            {"x-registry-config": S.String, "x-registry-mirror": S.String, "x-page": S.String}
        ),
    ).annotate(
        RedactedNames, {"query": ["buildargs", "remote"], "headers": [re.compile("^x-registry-")]}
    )
    api = HttpApi.make("Api").add(HttpApiGroup.make("images").add(build))
    sent: list[tuple[HttpClientRequest, str]] = []

    def program() -> Any:
        c = yield from client.make_with(
            api, http_client=_responding(status=204, sent=sent), base_url="http://test"
        )
        yield from get_group(c, api.groups["images"]).method("build")(
            query={
                "buildargs": {"NPM_TOKEN": "s3cret"},
                "remote": "https://user:pass@host/repo.git",
                "t": "app",
            },
            headers={
                "x-registry-config": "cfg-s3cret",
                "x-registry-mirror": "mirror",
                "x-page": "1",
            },
        )

    attributes = _traced(program).attributes
    assert attributes["url.full"] == (
        "http://test/build?buildargs%5BNPM_TOKEN%5D=REDACTED&remote=REDACTED&t=app"
    )
    assert attributes["url.query"] == "buildargs%5BNPM_TOKEN%5D=REDACTED&remote=REDACTED&t=app"
    assert attributes["http.request.header.x-registry-config"] == "<redacted>"
    assert attributes["http.request.header.x-registry-mirror"] == "<redacted>"
    assert attributes["http.request.header.x-page"] == "1"
    # The wire is unchanged.
    ((request, url),) = sent
    assert url == (
        "http://test/build?buildargs%5BNPM_TOKEN%5D=s3cret"
        "&remote=https%3A%2F%2Fuser%3Apass%40host%2Frepo.git&t=app"
    )
    assert request.headers["x-registry-config"] == "cfg-s3cret"


def test_redacted_names_combines_names_declared_on_the_api_group_and_endpoint() -> None:
    """HttpApiClient / RedactedNames / combines names declared on the API, group and endpoint
    with the current defaults"""
    names = ("a", "b", "c", "sig", "page")
    get = ep.get("get", "/get", query=struct(dict.fromkeys(names, S.String))).annotate(
        RedactedNames, {"query": ["c"]}
    )
    group = HttpApiGroup.make("test").add(get).annotate(RedactedNames, {"query": ["b"]})
    api = HttpApi.make("Api").add(group).annotate(RedactedNames, {"query": ["a"]})
    sent: list[tuple[HttpClientRequest, str]] = []

    def program() -> Any:
        c = yield from client.make_with(
            api, http_client=_responding(status=204, sent=sent), base_url="http://test"
        )
        yield from get_group(c, api.groups["test"]).method("get")(
            query={"a": "1", "b": "2", "c": "3", "sig": "4", "page": "5"}
        )

    attributes = _traced(program).attributes
    assert attributes["url.query"] == "a=REDACTED&b=REDACTED&c=REDACTED&sig=REDACTED&page=5"
    assert [url for _, url in sent] == ["http://test/get?a=1&b=2&c=3&sig=4&page=5"]


_SECRET = S.RedactedFromValue(S.String)
_VISIBLE_AND_SECRET = {"token": redacted.make("s3cret"), "id": "visible"}


def _client_of(api: Any, http: HttpClientService[Any], base_url: str | None = "http://test") -> Any:
    """The test group of ``api``'s client over ``http``."""
    made = client.make_with(api, http_client=http, base_url=base_url)
    return made.map(lambda c: get_group(c, api.groups["test"]))


def test_redacts_redacted_params_query_headers_and_get_payload_fields_without_listing_them() -> (
    None
):
    """HttpApiClient / RedactedNames / redacts Redacted params, query, headers and GET payload fields without listing them"""  # noqa: E501
    build = ep.post(
        "build",
        "/build/:token/:id",
        params=struct({"token": _SECRET, "id": S.String}),
        query=struct({"remote": _SECRET, "filter": struct({"secret": _SECRET}), "t": S.String}),
        headers=struct(
            {"x-token": _SECRET, "x-optional": _SECRET, "x-page": S.String},
            optional=["x-optional"],
        ),
    )
    search = ep.get("search", "/search", payload=struct({"token": _SECRET, "q": S.String}))
    api = HttpApi.make("Api").add(HttpApiGroup.make("test").add(build, search))
    sent: list[tuple[HttpClientRequest, str]] = []
    http = _responding(status=204, sent=sent)

    def built() -> Any:
        test = yield from _client_of(api, http)
        yield from test.method("build")(
            params={"token": redacted.make("s3cret"), "id": "s3cret"},
            query={
                "remote": redacted.make("https://user:pass@host/repo.git"),
                "filter": {"secret": redacted.make("nested-s3cret")},
                "t": "app",
            },
            headers={
                "x-token": redacted.make("hdr-s3cret"),
                "x-optional": redacted.make("opt-s3cret"),
                "x-page": "1",
            },
        )

    attributes = _traced(built).attributes
    query = "remote=REDACTED&filter%5Bsecret%5D=REDACTED&t=app"
    assert attributes["url.full"] == f"http://test/build/REDACTED/s3cret?{query}"
    assert attributes["url.path"] == "/build/REDACTED/s3cret"
    assert attributes["url.query"] == query
    assert attributes["http.request.header.x-token"] == "<redacted>"
    assert attributes["http.request.header.x-optional"] == "<redacted>"
    assert attributes["http.request.header.x-page"] == "1"
    # The wire is unchanged.
    request, url = sent.pop()
    assert url == (
        "http://test/build/s3cret/s3cret?remote=https%3A%2F%2Fuser%3Apass%40host%2Frepo.git"
        "&filter%5Bsecret%5D=nested-s3cret&t=app"
    )
    assert request.headers["x-token"] == "hdr-s3cret"
    assert request.headers["x-optional"] == "opt-s3cret"

    def searched() -> Any:
        test = yield from _client_of(api, http)
        yield from test.method("search")(payload={"token": redacted.make("s3cret"), "q": "app"})

    attributes = _traced(searched).attributes
    assert attributes["url.full"] == "http://test/search?token=REDACTED&q=app"
    assert attributes["url.query"] == "token=REDACTED&q=app"
    assert sent.pop()[1] == "http://test/search?token=s3cret&q=app"


def test_fails_closed_when_redacted_keys_are_renamed_or_the_path_prefix_is_rewritten() -> None:
    """HttpApiClient / RedactedNames / fails closed when Redacted keys are renamed or a middleware rewrites the path prefix"""  # noqa: E501
    renamed_query = ep.post(
        "renamedQuery",
        "/renamed",
        query=struct({"token": _SECRET, "t": S.String}).pipe(S.encode_keys({"token": "tok"})),
    )
    renamed_params = ep.get(
        "renamedParams",
        "/p/:tok/:id",
        params=struct({"token": _SECRET, "id": S.String}).pipe(S.encode_keys({"token": "tok"})),
    )
    record_param = ep.get("recordParam", "/record/:tok$1", params=S.Record(S.String, _SECRET))
    api = HttpApi.make("Api").add(
        HttpApiGroup.make("test").add(renamed_query, renamed_params, record_param)
    )
    base_url = "http://test/api/v1"
    sent: list[tuple[HttpClientRequest, str]] = []
    http = _responding(status=204, sent=sent)

    def attributes(method: str, http: HttpClientService[Any], **request: Any) -> Any:
        def program() -> Any:
            test = yield from _client_of(api, http, base_url)
            yield from test.method(method)(**request)

        return _traced(program).attributes

    seen = attributes("renamedQuery", http, query={"token": redacted.make("s3cret"), "t": "app"})
    assert seen["url.query"] == "tok=REDACTED&t=REDACTED"
    assert sent.pop()[1] == "http://test/api/v1/renamed?tok=s3cret&t=app"

    seen = attributes("renamedParams", http, params=_VISIBLE_AND_SECRET)
    assert seen["url.path"] == "/api/v1/p/REDACTED/REDACTED"
    assert sent.pop()[1] == "http://test/api/v1/p/s3cret/visible"

    seen = attributes("recordParam", http, params={"tok": redacted.make("s3cret")})
    assert seen["url.full"] == "http://test/api/v1/record/REDACTED$1"
    assert seen["url.path"] == "/api/v1/record/REDACTED$1"
    assert sent.pop()[1] == "http://test/api/v1/record/s3cret$1"

    def failing() -> Any:
        test = yield from _client_of(api, _responding("boom", status=500), base_url)
        return (
            yield from test.method("recordParam")(params={"tok": redacted.make("s3cret")}).flip()
        )

    error = _run(effect.gen(failing))
    assert isinstance(error, HttpClientError)
    assert "GET http://test/api/v1/record/REDACTED$1" in error.message
    assert "s3cret" not in repr(error.to_json())

    rewritten = http.map_request(lambda request: request.prepend_url("/s3cret"))
    seen = attributes("renamedParams", rewritten, params=_VISIBLE_AND_SECRET)
    assert seen["url.full"] == "http://test/REDACTED"
    assert seen["url.path"] == "/REDACTED"


def test_keeps_an_outer_endpoints_path_redaction_for_an_endpoint_called_from_its_middleware() -> (
    None
):
    """HttpApiClient / RedactedNames / keeps an outer endpoint's path redaction for an endpoint called from its middleware"""  # noqa: E501

    class Auth(HttpApiMiddleware, key="HttpApiClient/RedactedNames/Auth"):
        pass

    secret = ep.get("secret", "/secret/:token", params=struct({"token": _SECRET}))
    lookup = ep.get("lookup", "/lookup/:id", params=struct({"id": S.String}))
    api = HttpApi.make("Api").add(HttpApiGroup.make("test").add(secret).middleware(Auth))
    inner_api = HttpApi.make("InnerApi").add(HttpApiGroup.make("test").add(lookup))
    http = _responding(status=204)
    spans: list[NativeSpan] = []

    def make(request: SpanRequest) -> NativeSpan:
        spans.append(NativeSpan(request))
        return spans[-1]

    def program() -> Any:
        inner = yield from _client_of(inner_api, http)

        def auth(options: ClientMiddlewareOptions) -> Any:
            looked_up = inner.method("lookup").response_only(params={"id": "s3cret"})
            return looked_up.and_then(options.next(options.request))

        test = yield from _client_of(api, http).pipe(fx.provide(layer_client(Auth, auth)))
        yield from test.method("secret")(params={"token": redacted.make("s3cret")})

    _run(effect.gen(program).with_tracer(Tracer(make)))
    assert [span.attributes["url.path"] for span in spans] == ["/REDACTED", "/secret/REDACTED"]


def test_redacts_redacted_path_params_in_client_error_messages_and_json() -> None:
    """HttpApiClient / RedactedNames / redacts Redacted path params in client error messages and JSON while keeping plain params visible"""  # noqa: E501
    get = ep.get("get", "/p/:token/:id", params=struct({"token": _SECRET, "id": S.String}))
    api = HttpApi.make("Api").add(HttpApiGroup.make("test").add(get))
    boom = _responding("boom", status=500)

    def failure(http: HttpClientService[Any], base_url: str | None) -> Any:
        def program() -> Any:
            test = yield from _client_of(api, http, base_url)
            return (yield from test.method("get")(params=_VISIBLE_AND_SECRET).flip())

        return effect.gen(program)

    error = _run(failure(boom, "http://test"))
    assert isinstance(error, HttpClientError)
    assert "GET http://test/p/REDACTED/visible" in error.message
    assert "s3cret" not in error.message
    assert "/p/REDACTED/visible" in repr(error.to_json())
    assert "s3cret" not in repr(error.to_json())

    invalid_url = _run(failure(boom, None))
    assert isinstance(invalid_url, HttpClientError)
    assert isinstance(invalid_url.reason, InvalidUrlError)
    assert "GET /p/REDACTED/visible" in invalid_url.message
    assert "s3cret" not in repr(invalid_url.to_json())
    assert "s3cret" not in repr(invalid_url.reason.to_json())
    assert invalid_url.cause is not None

    never = make_http_client(lambda *_: effect.never).timeout("10 millis")

    def timed_out() -> Any:
        fiber = yield from failure(never, "http://test").fork()
        yield from adjust("10 millis")
        return (yield from fiber.join())

    timeout_error = _run(effect.gen(timed_out).pipe(fx.provide(TestClock.layer())))
    assert isinstance(timeout_error, HttpClientError)
    assert "GET http://test/p/REDACTED/visible" in timeout_error.message
    assert "s3cret" not in timeout_error.message
    assert "/p/REDACTED/visible" in repr(timeout_error.to_json())
    assert "s3cret" not in repr(timeout_error.to_json())


def test_records_the_declared_path_template_only_on_the_endpoint_request() -> None:
    """HttpApiClient / records the declared path template only on the endpoint request"""
    from pyfect.http import request as client_request

    class Auth(HttpApiMiddleware, key="HttpApiClient/UrlTemplate/Auth"):
        pass

    get = ep.get("get", "/users/:id", params=struct({"id": S.String}))
    group = HttpApiGroup.make("users").add(get).prefix("/v1").middleware(Auth)
    api = HttpApi.make("Api").add(group)
    spans: list[NativeSpan] = []

    def make(request: SpanRequest) -> NativeSpan:
        spans.append(NativeSpan(request))
        return spans[-1]

    def send(
        request: HttpClientRequest, url: fx.Url, *_: Any
    ) -> Effect[HttpClientResponse, HttpClientError]:
        redirect = {"location": "http://other/tenants/7/v1/users/42"}
        return effect.succeed(
            response.make(request, status=302, headers=redirect)
            if url.hostname == "localhost"
            else response.make(request, status=204)
        )

    transport = make_http_client(send)

    def auth(options: ClientMiddlewareOptions) -> Any:
        # A helper request whose path ends with the endpoint's path
        allowed = transport.execute(client_request.post("http://acl/v1/users/42"))
        return allowed.and_then(options.next(options.request))

    def custom(_request: HttpClientRequest, template: str | None) -> str:
        return f"custom {template}"

    def program() -> Any:
        c = yield from client.make_with(
            api, http_client=transport.follow_redirects(), base_url="http://localhost/tenants/7"
        ).pipe(fx.provide(layer_client(Auth, auth)))
        call = get_group(c, group).method("get").response_only(params={"id": "42"})
        yield from call
        yield from call.pipe(fx.provide_service(SpanNameGenerator, custom))

    _run(effect.gen(program).with_tracer(Tracer(make)))
    sent = [s for s in spans if s.kind == "client"]
    assert [(span.name, span.attributes.get("url.template")) for span in sent] == [
        ("POST", None),
        ("GET /v1/users/:id", "/v1/users/:id"),
        ("GET", None),
        ("custom None", None),
        ("custom /v1/users/:id", "/v1/users/:id"),
        ("custom None", None),
    ]


def test_applies_transform_client_to_endpoint_clients_exactly_once() -> None:
    """HttpApiClient / applies transformClient to endpoint clients exactly once"""
    group = HttpApiGroup.make("test").add(ep.get("health", "/health"))
    api = HttpApi.make("Api").add(group)
    sent: list[tuple[HttpClientRequest, str]] = []
    transformations: list[object] = []

    def transform(http: HttpClientService[Any]) -> HttpClientService[Any]:
        transformations.append(http)
        return http.map_request(lambda r: r.prepend_url("https://api.example.com"))

    def program() -> Any:
        health = yield from client.endpoint(
            api,
            group,
            group.endpoints["health"],
            http_client=_responding(status=204, sent=sent),
            transform_client=transform,
        )
        yield from health.response_only()
        yield from health.response_only()

    _run(effect.gen(program))
    assert len(transformations) == 1
    assert [url for _, url in sent] == ["https://api.example.com/health"] * 2


def test_from_group_builds_a_group_client_with_the_http_client_and_client_middleware() -> None:
    """HttpApiClient / fromGroup / builds a group client with the HttpClient and client middleware from the context"""  # noqa: E501

    class Auth(HttpApiMiddleware, key="HttpApiClient/fromGroup/Auth"):
        pass

    users = (
        HttpApiGroup.make("users")
        .add(
            ep.get(
                "getUser",
                "/users/:id",
                params=struct({"id": S.String}),
                success=struct({"id": S.String}),
            )
        )
        .middleware(Auth)
    )
    sent: list[tuple[HttpClientRequest, str]] = []
    middleware_groups: list[object] = []

    def auth(options: ClientMiddlewareOptions) -> Any:
        middleware_groups.append(options.group)
        return options.next(options.request)

    def program() -> Any:
        users_client = yield from client.from_group(users, base_url="https://api.example.com")
        return (yield from users_client.method("getUser")(params={"id": "1"}))

    user = _run(
        effect.gen(program)
        .pipe(fx.provide_service(HttpClient, _responding('{"id":"1"}', sent=sent)))
        .pipe(fx.provide(layer_client(Auth, auth)))
    )
    assert user == {"id": "1"}
    assert [url for _, url in sent] == ["https://api.example.com/users/1"]
    assert middleware_groups == [users]


_OPERATIONS_API = HttpApi.make("Api").add(
    HttpApiGroup.make("operations").add(
        ep.post("wait", "/operations/:id:wait", params=struct({"id": S.String}))
    )
)


def test_literal_action_suffixes_url_builder_preserves_the_undeclared_action_suffix() -> None:
    """HttpApiClient / literal action suffixes / urlBuilder preserves the undeclared action suffix"""  # noqa: E501
    urls = client.url_builder(_OPERATIONS_API, base_url="https://api.example.com")
    wait = _endpoint(_OPERATIONS_API, "operations", "wait")
    assert urls(wait, params={"id": "op_1"}) == "https://api.example.com/operations/op_1:wait"


def _sent_urls(
    api: Any, group: str, use: Any, *, base_url: str
) -> tuple[Exit[Any, Any], list[str]]:
    sent: list[tuple[HttpClientRequest, str]] = []

    def program() -> Any:
        c = yield from client.make_with(
            api, http_client=_responding(status=204, sent=sent), base_url=base_url
        )
        return (yield from use(get_group(c, api.groups[group])))

    exit_ = _run(effect.gen(program).exit())
    return exit_, [url for _, url in sent]


def test_literal_action_suffixes_make_sends_the_request_with_the_literal_action_suffix() -> None:
    """HttpApiClient / literal action suffixes / make sends the request with the literal action suffix"""  # noqa: E501
    exit_, urls = _sent_urls(
        _OPERATIONS_API,
        "operations",
        lambda g: g.method("wait")(params={"id": "op_1"}),
        base_url="https://api.example.com",
    )
    assert isinstance(exit_, Success), exit_
    assert urls == ["https://api.example.com/operations/op_1:wait"]


def _sent_bodies(api: Any, group: str, identifier: str, *payloads: object) -> list[Any]:
    """The body each call of an endpoint sends, or its failure, one call per payload."""
    sent: list[tuple[HttpClientRequest, str]] = []

    def program() -> Any:
        c = yield from client.make_with(
            api, http_client=_responding(status=204, sent=sent), base_url="http://test"
        )
        method = get_group(c, api.groups[group]).method(identifier)
        out: list[Any] = []
        for payload in payloads:
            exit_ = yield from method(payload=payload).exit()
            out.append(sent[-1][0].body if isinstance(exit_, Success) else exit_)
            sent.clear()
        return out

    return _run(effect.gen(program))


def _schema_error(exit_: object) -> bool:
    return isinstance(exit_, Failure) and isinstance(exit_.cause.squash(), SchemaError)


def test_sends_an_optional_no_content_payload_only_when_it_is_supplied() -> None:
    """sends an optional NoContent payload only when it is supplied"""
    api = HttpApi.make("Api").add(
        HttpApiGroup.make("group").add(
            ep.post("echo", "/echo", payload=(api_schema.NoContent, struct({"name": S.String})))
        )
    )
    named, empty, invalid = _sent_bodies(api, "group", "echo", {"name": "x"}, None, {"name": 1})
    assert named == http_body.text('{"name":"x"}', "application/json")
    assert empty == http_body.EMPTY
    assert _schema_error(invalid)


def test_encodes_a_payload_codec_targeting_void_using_its_wire_schema() -> None:
    """encodes a payload codec targeting Void using its wire schema"""
    ping = S.String.pipe(
        S.decode_to(S.Void, T.transform(decode=lambda _: None, encode=lambda _: "ping"))
    )
    api = HttpApi.make("Api").add(
        HttpApiGroup.make("group").add(ep.post("ping", "/ping", payload=ping))
    )
    [body] = _sent_bodies(api, "group", "ping", None)
    assert body == http_body.text('"ping"', "application/json")


def test_runs_checks_on_no_content_payloads() -> None:
    """runs checks on NoContent payloads"""
    api = HttpApi.make("Api").add(
        HttpApiGroup.make("group").add(
            ep.post(
                "echo",
                "/echo",
                payload=(
                    api_schema.NoContent.check(S.make_filter(lambda _: False)),
                    struct({"name": S.String}),
                ),
            )
        )
    )
    empty, named = _sent_bodies(api, "group", "echo", None, {"name": "x"})
    assert _schema_error(empty)
    assert named == http_body.text('{"name":"x"}', "application/json")


def test_encodes_path_parameters_when_executing_requests() -> None:
    """HttpApiClient / encodes path parameters when executing requests"""
    api = HttpApi.make("Api").add(
        HttpApiGroup.make("stacks").add(
            ep.get(
                "listResources",
                "/state/stacks/:stack/stages/:stage/resources",
                params=struct({"stack": S.String, "stage": S.String}),
            )
        )
    )
    exit_, urls = _sent_urls(
        api,
        "stacks",
        lambda g: g.method("listResources").response_only(
            params={"stack": "a/b", "stage": "prod/blue"}
        ),
        base_url="https://api.example.com",
    )
    assert isinstance(exit_, Success), exit_
    assert urls == ["https://api.example.com/state/stacks/a%2Fb/stages/prod%2Fblue/resources"]


def test_omits_optional_path_parameters_when_executing_requests() -> None:
    """HttpApiClient / omits optional path parameters when executing requests"""
    api = HttpApi.make("Api").add(
        HttpApiGroup.make("files").add(
            ep.get(
                "download", "/files/:path?", params=struct({"path": S.String}, optional=["path"])
            )
        )
    )

    def use(g: Any) -> Any:
        download = g.method("download").response_only
        return download(params={}).zip(download(params={"path": "a/b"}))

    exit_, urls = _sent_urls(api, "files", use, base_url="https://api.example.com")
    assert isinstance(exit_, Success), exit_
    assert urls == ["https://api.example.com/files", "https://api.example.com/files/a%2Fb"]


@pytest.mark.parametrize("segment", [".", ".."])
def test_rejects_dot_segment_path_parameters_before_sending_requests(segment: str) -> None:
    """HttpApiClient / rejects dot segment path parameters before sending requests"""
    api = HttpApi.make("Api").add(
        HttpApiGroup.make("users").add(
            ep.delete("remove", "/users/:id", params=struct({"id": S.String}))
        )
    )
    exit_, urls = _sent_urls(
        api,
        "users",
        lambda g: g.method("remove").response_only(params={"id": segment}),
        base_url="https://api.example.com/api/v1",
    )
    assert urls == []
    assert isinstance(exit_, Failure)
    assert exit_.cause.has_dies


_STRICT: S.ParseOptions = {"on_excess_property": "error"}
_NAME = struct({"name": S.String})


def test_slot_api_annotations_replace_endpoint_parse_options_for_request_codecs() -> None:
    """HttpApiClient / slot ParseOptions / API slot annotations replace endpoint ParseOptions for request codecs"""  # noqa: E501
    group = HttpApiGroup.make("test").add(
        ep.post(
            "create",
            "/users/:id",
            params=struct({"id": S.String}),
            query=struct({"q": S.String}),
            headers=struct({"x-api-key": S.String}),
            payload=_NAME,
        ).annotate(ParseOptions, _STRICT)
    )
    request: dict[str, Any] = {
        "params": {"id": "1", "extraParam": "p"},
        "query": {"q": "x", "extraQuery": "q"},
        "headers": {"x-api-key": "key", "x-extra": "h"},
        "payload": {"name": "Ada", "extraPayload": True},
    }
    sent: list[tuple[HttpClientRequest, str]] = []

    def create(api: Any) -> str:
        exit_ = _exit(
            api, _responding(status=204, sent=sent), lambda g: g.method("create")(**request)
        )
        return _messages(exit_)

    # Encoded in order: params, payload, headers, query.
    api = HttpApi.make("Api").add(group)
    assert "extraParam" in create(api)
    api = api.annotate(ParamsParseOptions, {})
    assert "extraPayload" in create(api)
    # Replaces ParseOptions: on_excess_property is not merged in.
    api = api.annotate(PayloadParseOptions, {"errors": "first"})
    assert "x-extra" in create(api)
    api = api.annotate(HeadersParseOptions, {})
    assert "extraQuery" in create(api)
    api = api.annotate(QueryParseOptions, {})
    assert isinstance(
        _exit(api, _responding(status=204, sent=sent), lambda g: g.method("create")(**request)),
        Success,
    )
    assert [url for _, url in sent] == ["http://test/users/1?q=x"]
    assert sent[0][0].headers.get("x-api-key") == "key"
    assert sent[0][0].headers.get("x-extra") is None
    urls = client.url_builder(api)
    url = urls(group.endpoints["create"], params=request["params"], query=request["query"])
    assert url == "/users/1?q=x"


def test_slot_buffered_responses_decode_headers_success_and_error_bodies_with_their_own_slots() -> (
    None
):
    """HttpApiClient / slot ParseOptions / buffered responses decode headers, success and error bodies with their own slots"""  # noqa: E501
    group = HttpApiGroup.make("test").add(
        ep.get(
            "get",
            "/user",
            success=api_schema.WithHeaders(_NAME, struct({"x-count": S.Int})),
            error=api_schema.status(400)(_NAME),
        ).annotate(ParseOptions, _STRICT)
    )

    def get(api: Any, status: int) -> Exit[Any, Any]:
        http = _responding(
            '{"name":"Ada","extra":true}',
            status=status,
            headers={"content-type": "application/json", "server": "test", "x-count": "1"},
        )
        return _exit(api, http, lambda g: g.method("get")())

    api = HttpApi.make("Api").add(group).annotate(SuccessParseOptions, {})
    assert '["content-type"]' in _messages(get(api, 200))
    api = api.annotate(HeadersParseOptions, {})
    assert get(api, 200) == Success(api_schema.with_headers({"name": "Ada"}, {"x-count": 1}))
    strict_error = get(api, 400)
    assert isinstance(strict_error, Failure)
    assert isinstance(strict_error.cause.squash(), HttpClientError)
    assert get(api.annotate(ErrorParseOptions, {}), 400) == Failure(cause.fail({"name": "Ada"}))


def test_slot_streamed_with_headers_responses_decode_headers_and_events_with_their_own_slots() -> (
    None
):
    """HttpApiClient / slot ParseOptions / streamed WithHeaders responses decode headers and events with their own slots"""  # noqa: E501
    group = HttpApiGroup.make("test").add(
        ep.get(
            "events",
            "/events",
            success=api_schema.WithHeaders(
                api_schema.StreamSse(data=_NAME, error=_STREAM_ERROR), struct({"x-count": S.Int})
            ),
        )
    )

    def events(api: Any) -> Exit[Any, Any]:
        http = _responding(
            lambda: _chunks('data: {"name":"Ada","extra":true}\n\n'),
            headers={**_SSE, "x-count": "1"},
        )
        return _exit(
            api,
            http,
            lambda g: g.method("events")().flat_map(
                lambda v: v.body.run_collect().map(lambda e: (list(e), v.headers))
            ),
        )

    api = (
        HttpApi.make("Api")
        .add(group)
        .annotate(ParseOptions, _STRICT)
        .annotate(HeadersParseOptions, {})
    )
    assert '["data"]["extra"]' in _messages(events(api))
    assert events(api.annotate(SuccessParseOptions, {})) == Success(
        ([{"name": "Ada"}], {"x-count": 1})
    )


class Invalid(S.TaggedError):
    a: float
    b: float


def test_slot_encode_to_with_headers_decodes_header_transformations_with_headers_options() -> None:
    """HttpApiClient / slot ParseOptions / encodeToWithHeaders decodes header transformations with HeadersParseOptions"""  # noqa: E501
    invalid = api_schema.encode_to_with_headers(
        Invalid,
        body=api_schema.status(400)(S.String.pipe(api_schema.as_text())),
        headers=struct({"x-a": S.FiniteFromString, "x-b": S.FiniteFromString}),
        decode=lambda p: Invalid(a=p["headers"]["x-a"], b=p["headers"]["x-b"]),
        encode=lambda e: {"body": "invalid", "headers": {"x-a": e.a, "x-b": e.b}},
    )
    api = (
        _api(ep.get("get", "/invalid", error=invalid))
        .annotate(ParseOptions, {"errors": "first"})
        .annotate(HeadersParseOptions, {"errors": "all"})
    )
    http = _responding(
        "invalid", status=400, headers={"content-type": "text/plain", "x-a": "bad", "x-b": "bad"}
    )
    exit_ = _messages(_exit(api, http, lambda g: g.method("get")()))
    assert '["x-a"]' in exit_
    assert '["x-b"]' in exit_


def test_slot_encode_to_with_headers_validates_the_mapped_response_value() -> None:
    """HttpApiClient / slot ParseOptions / encodeToWithHeaders validates the mapped response value"""  # noqa: E501
    positive = S.Number.check(S.is_greater_than(0))
    response_schema = api_schema.encode_to_with_headers(
        positive,
        body=S.String.pipe(api_schema.as_text()),
        headers=struct({"x-value": S.FiniteFromString}),
        decode=lambda p: p["headers"]["x-value"],
        encode=lambda v: {"body": "value", "headers": {"x-value": v}},
    )
    api = _api(ep.get("get", "/value", success=response_schema))
    http = _responding("value", headers={"content-type": "text/plain", "x-value": "-1"})
    assert "greater than 0" in _messages(_exit(api, http, lambda g: g.method("get")()))


def test_stores_proto_client_identifiers_as_own_properties() -> None:
    """HttpApiClient / stores __proto__ client identifiers as own properties"""
    group = HttpApiGroup.make("__proto__").add(ep.get("__proto__", "/proto"))
    api = HttpApi.make("Api").add(group)
    http = _responding(status=204)

    def program() -> Any:
        whole = yield from client.make_with(api, http_client=http, base_url="http://test")
        alone = yield from client.group(api, group, http_client=http, base_url="http://test")
        yield from get_group(whole, group).method("__proto__")()
        yield from alone.method("__proto__")()

    assert isinstance(_run(effect.gen(program).exit()), Success)


def test_streaming_decodes_a_stream_with_listed_content_types_regardless_of_the_received_one() -> (
    None
):
    """HttpApiClient / streaming responses / decodes a stream with listed content types regardless of the received content type"""  # noqa: E501
    api = _api(
        ep.get(
            "events",
            "/events",
            success=api_schema.StreamNdjson(
                struct({"id": S.Number}), content_type=["application/jsonl", "application/json"]
            ),
        )
    )
    for content_type in ("application/json", "text/plain"):
        http = _responding(_chunks('{"id":1}\n'), headers={"content-type": content_type})
        assert _exit(api, http, lambda g: _collect(g.method("events"))) == Success([{"id": 1}])


_WAIT = HttpApiGroup.make("containers").add(
    ep.post(
        "wait",
        "/containers/:id/wait",
        params=struct({"id": S.String}),
        success=struct({"StatusCode": S.Number}),
        error=EndpointError,
    )
)
_WAIT_API = HttpApi.make("WaitApi").add(_WAIT)


def test_decode_response_decodes_a_response_only_body_that_arrives_after_the_head() -> None:
    """HttpApiClient / decodeResponse / decodes a response-only body that arrives after the head"""
    body = fx.Deferred[bytes]()
    http = _responding(
        stream.from_effect(body.wait()), headers={"content-type": "application/json"}
    )
    decode = client.decode_response(_WAIT_API, _WAIT, _WAIT.endpoints["wait"])

    def program() -> Any:
        c = yield from client.make_with(_WAIT_API, http_client=http, base_url="http://test")
        wait = get_group(c, _WAIT).method("wait")
        head = yield from wait.response_only(params={"id": "1"})
        fiber = yield from decode(head).fork()
        yield from body.succeed(b'{"StatusCode":0}')
        return (yield from fiber.join())

    assert _run(effect.gen(program)) == {"StatusCode": 0}


def test_decode_response_fails_with_declared_errors_like_decoded_only() -> None:
    """HttpApiClient / decodeResponse / fails with declared errors like decoded-only"""
    from pyfect.http import request as client_request

    raw = response.make(
        client_request.post("http://test/containers/1/wait"),
        b'{"_tag":"EndpointError","message":"no such container"}',
        status=400,
        headers={"content-type": "application/json"},
    )
    decode = client.decode_response(_WAIT_API, _WAIT, _WAIT.endpoints["wait"])
    assert _run(decode(raw).flip()) == EndpointError(message="no such container")
