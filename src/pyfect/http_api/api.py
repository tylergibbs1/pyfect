"""HTTP APIs (Effect's ``HttpApi``): groups of endpoints under one
identifier, served by ``HttpApiBuilder``, called with ``HttpApiClient`` and
documented by ``OpenApi``::

    api = HttpApi.make("app").add(Users).add(Posts)  # HttpApi[Users | Posts]
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import (
    TYPE_CHECKING,
    Any,
    Generic,
    Never,
    Protocol,
    Self,
    TypedDict,
    TypeVar,
    overload,
)

from pyfect._pipe import pipe_one
from pyfect.context import Context, Tag, TagLike
from pyfect.http.headers import Pattern
from pyfect.http.method import has_body
from pyfect.http.router._route import redacted_param_names
from pyfect.http_api import _path
from pyfect.http_api import schema as api_schema
from pyfect.http_api._redacted_keys import redacted_keys
from pyfect.http_api.endpoint import (
    AnyEndpoint,
    error_schemas,
    payload_schemas,
    success_schemas,
)
from pyfect.http_api.group import AnyGroup, HttpApiGroup
from pyfect.http_api.middleware import AnyMiddleware
from pyfect.schema import ParseOptions as SchemaParseOptions
from pyfect.schema import Top

G_co = TypeVar("G_co", covariant=True, default=Never)


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class HttpApi(Generic[G_co]):
    """An API of the groups ``G`` (group classes), by identifier."""

    identifier: str
    groups: Mapping[str, AnyGroup] = field(default_factory=dict[str, AnyGroup])
    annotations: Context[Any] = field(default_factory=Context.empty)

    if TYPE_CHECKING:
        # The groups seen contravariantly, for ``ApiWith``.
        def _has_group(self, group: type[G_co], /) -> None: ...  # pyright: ignore[reportGeneralTypeIssues]
        # The groups seen covariantly, for ``ApiServing``.
        def _group_types(self) -> type[G_co]: ...

    @staticmethod
    def make(identifier: str) -> HttpApi[Never]:
        return HttpApi(identifier)

    @overload
    def add[G1: HttpApiGroup[Any]](self, g1: type[G1], /) -> HttpApi[G_co | G1]: ...
    @overload
    def add[G1: HttpApiGroup[Any], G2: HttpApiGroup[Any]](
        self, g1: type[G1], g2: type[G2], /
    ) -> HttpApi[G_co | G1 | G2]: ...
    @overload
    def add[G1: HttpApiGroup[Any], G2: HttpApiGroup[Any], G3: HttpApiGroup[Any]](
        self, g1: type[G1], g2: type[G2], g3: type[G3], /
    ) -> HttpApi[G_co | G1 | G2 | G3]: ...
    def add(self, *groups: AnyGroup) -> HttpApi[Any]:
        """This API with more groups (a group replaces one with its
        identifier)."""
        added = dict(self.groups)
        for group in groups:
            added[group.identifier] = group
        return replace(self, groups=added)

    def add_http_api[G2](self, api: HttpApi[G2], /) -> HttpApi[G_co | G2]:
        """This API with the groups of ``api``, which keep its annotations
        under their own."""
        added: dict[str, AnyGroup] = dict(self.groups)
        for key, group in api.groups.items():
            added[key] = group.annotate_merge(api.annotations.merge(group.annotations))
        return HttpApi(self.identifier, added, self.annotations)

    def prefix(self, prefix: str) -> Self:
        """This API with every endpoint under ``prefix``."""
        return replace(self, groups={k: g.prefix(prefix) for k, g in self.groups.items()})

    def middleware(self, middleware: AnyMiddleware) -> Self:
        """This API with every endpoint wrapped by ``middleware``. Only the
        run time changes: the handlers and clients are typed by their
        groups' middleware."""
        return replace(self, groups={k: g.middleware(middleware) for k, g in self.groups.items()})

    def annotate[S, T](self, tag: TagLike[S, T], value: S) -> Self:
        return replace(self, annotations=self.annotations.add(tag, value))

    def annotate_merge(self, annotations: Context[Any]) -> Self:
        return replace(self, annotations=self.annotations.merge(annotations))

    def pipe[B](self, f: Callable[[Self], B], /, *more: Never) -> B:
        return pipe_one(self, f, more)


type AnyApi = HttpApi[Any]


class ApiWith[G](Protocol):
    """An ``HttpApi`` that has the group ``G``. A parameter ``api:
    HttpApi[G]`` beside ``group: type[G]`` would widen ``G`` to take any
    group (``HttpApi`` is covariant); matched through ``_has_group``, the
    api's groups bound ``G`` from above, so a group it lacks is an error."""

    def _has_group(self, group: type[G], /) -> None: ...


class ApiServing[G, S](Protocol):
    """An ``HttpApi`` of the groups ``G`` that has the groups ``S``: ``G``
    is read from the api, and ``S`` bounded by it from above as in
    ``ApiWith``, so a function can take both from one argument."""

    def _has_group(self, group: type[S], /) -> None: ...
    def _group_types(self) -> type[G]: ...


def api_of(api: ApiWith[Any]) -> AnyApi:
    """The ``HttpApi`` behind an ``ApiWith`` (every one is an ``HttpApi``)."""
    if not isinstance(api, HttpApi):
        raise TypeError(f"api must be an HttpApi, got {type(api).__name__}")
    return api


# --- reflection ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ReflectedEndpoint:
    """An endpoint as ``reflect`` sees it: its annotations merged over its
    group's and API's, and its buffered responses by status."""

    group: AnyGroup
    endpoint: AnyEndpoint
    merged_annotations: Context[Any]
    middleware: tuple[AnyMiddleware, ...]
    successes: Mapping[int, tuple[Top, ...]]
    errors: Mapping[int, tuple[Top, ...]]
    redacted_names: EndpointRedactedNames | None = None
    """What ``endpoint_redacted_names`` gives."""
    redacted_params: tuple[str, ...] = ()
    """What ``endpoint_redacted_params`` gives."""


def reflect(
    api: AnyApi,
    *,
    on_group: Callable[[AnyGroup, Context[Any]], None],
    on_endpoint: Callable[[ReflectedEndpoint], None],
    predicate: Callable[[AnyGroup, AnyEndpoint], bool] | None = None,
) -> None:
    """Visit every group (with its merged annotations) and endpoint."""
    for group in api.groups.values():
        group_annotations = api.annotations.merge(group.annotations)
        on_group(group, group_annotations)
        for endpoint in group.endpoints.values():
            if predicate is not None and not predicate(group, endpoint):
                continue
            on_endpoint(
                ReflectedEndpoint(
                    group,
                    endpoint,
                    group_annotations.merge(endpoint.annotations),
                    endpoint.middlewares,
                    _response_content(
                        success_schemas(endpoint), api_schema.get_status_success_schema
                    ),
                    _response_content(error_schemas(endpoint), api_schema.get_status_error_schema),
                    endpoint_redacted_names(api, group, endpoint),
                    endpoint_redacted_params(api, group, endpoint),
                )
            )


def _response_content(
    schemas: tuple[Top, ...], get_status: Callable[[Top], int]
) -> Mapping[int, tuple[Top, ...]]:
    result: dict[int, tuple[Top, ...]] = {}
    for schema in schemas:
        body = schema.schema if api_schema.is_with_headers(schema) else schema
        if api_schema.is_stream_schema(body) or api_schema.is_upgrade(body):
            continue
        status = get_status(schema)
        result[status] = (*result.get(status, ()), schema)
    return result


# --- annotations ---------------------------------------------------------------------


class AdditionalSchemas(Tag[tuple[Top, ...]], key="effect/http-api/HttpApi/AdditionalSchemas"):
    """Schemas OpenAPI documents in its components though no endpoint uses
    them."""


class ParseOptions(Tag[SchemaParseOptions], key="effect/http-api/HttpApi/ParseOptions"):
    """The parse options of every slot that has none of its own."""


class ParamsParseOptions(Tag[SchemaParseOptions], key="effect/http-api/HttpApi/ParamsParseOptions"):
    """Tag of the schema parse options for an endpoint's path parameters."""


class QueryParseOptions(Tag[SchemaParseOptions], key="effect/http-api/HttpApi/QueryParseOptions"):
    """Tag of the schema parse options for an endpoint's query parameters."""


class HeadersParseOptions(
    Tag[SchemaParseOptions], key="effect/http-api/HttpApi/HeadersParseOptions"
):
    """Tag of the schema parse options for an endpoint's request headers."""


class PayloadParseOptions(
    Tag[SchemaParseOptions], key="effect/http-api/HttpApi/PayloadParseOptions"
):
    """Tag of the schema parse options for an endpoint's payload."""


class SuccessParseOptions(
    Tag[SchemaParseOptions], key="effect/http-api/HttpApi/SuccessParseOptions"
):
    """Tag of the schema parse options for an endpoint's success response."""


class ErrorParseOptions(Tag[SchemaParseOptions], key="effect/http-api/HttpApi/ErrorParseOptions"):
    """Tag of the schema parse options for an endpoint's error responses."""


class RedactedNamesOptions(TypedDict, total=False):
    """The value of ``RedactedNames``."""

    query: Sequence[Pattern]
    headers: Sequence[Pattern]
    params: Sequence[str]


class RedactedNames(Tag[RedactedNamesOptions], key="effect/http-api/HttpApi/RedactedNames"):
    """Query parameters, headers and path params whose values are only sometimes secret,
    redacted in the client and server spans of an endpoint without being modelled as
    ``Redacted``. One whose schema holds a ``Redacted`` is hidden without being listed here.

    Names are wire names after encoding, matched as ``headers.is_redacted_name`` does: a
    string ignoring case, a ``re.Pattern`` by ``search``. A string query name also matches
    the bracketed keys of a nested parameter (``buildargs[NPM_TOKEN]`` for ``buildargs``).
    They extend ``url_params.CurrentRedactedNames`` and ``headers.CurrentRedactedNames``, and
    the names of the API, its groups and its endpoints are combined. ``add_http_api`` copies
    the added API's annotations onto its groups, so a group's own ``RedactedNames`` replaces
    them. Only URL and header attributes use these names: the values sent and decoded, and
    ``user_agent.original``, are unchanged::

        build = HttpApiEndpoint.post("build", "/build", query=...).annotate(
            RedactedNames, {"query": ["buildargs"], "headers": ["x-registry-config"]}
        )

    ``params`` are path param names, matched exactly. The client's spans and errors, the
    server span and the ``middleware.logger`` entry record the path with those values replaced
    by ``REDACTED``. On the server they are the route's ``redacted_params``.
    ``builder.endpoint`` returns a handler without a route, so set ``redacted_params`` on the
    route it is mounted with.
    """


@dataclass(frozen=True, slots=True)
class EndpointRedactedNames:
    """The ``RedactedNames`` of an API, group and endpoint combined, and the names whose
    schemas hold a ``Redacted``."""

    query: tuple[Pattern, ...]
    headers: tuple[Pattern, ...]
    schema_headers: tuple[Pattern, ...] = ()
    """The headers redacted for their schema alone. Unlike ``headers``, they still go with a
    redirect to another origin."""


_EVERY_NAME: Pattern = re.compile("")
"""For a schema that holds a ``Redacted`` under names it does not tell."""


def endpoint_redacted_names(
    api: AnyApi, group: AnyGroup, endpoint: AnyEndpoint
) -> EndpointRedactedNames | None:
    """The names ``RedactedNames`` declares on ``api``, ``group`` and ``endpoint``, and those
    ``endpoint``'s schemas hold a ``Redacted`` under."""
    query: list[Pattern] = []
    headers: list[Pattern] = []

    def add_query(name: Pattern) -> None:
        query.append(name)
        if isinstance(name, str):
            query.append(re.compile(f"^{re.escape(name)}\\[", re.IGNORECASE))

    for annotated in (api.annotations, group.annotations, endpoint.annotations):
        found = annotated.get_option(RedactedNames)
        if found is None:
            continue
        for name in found.value.get("query", ()):
            add_query(name)
        headers.extend(found.value.get("headers", ()))
    # Without a body, the payload is sent in the query.
    in_query = () if has_body(endpoint.method) else payload_schemas(endpoint)
    for schema in (endpoint.query, *in_query):
        for name in _schema_names(schema):
            add_query(name)
    schema_headers = _schema_names(endpoint.headers)
    if not query and not headers and not schema_headers:
        return None
    return EndpointRedactedNames(tuple(query), tuple(headers), schema_headers)


def _schema_names(schema: Top | None) -> tuple[Pattern, ...]:
    keys = redacted_keys(schema)
    return (_EVERY_NAME,) if keys is None else keys


def endpoint_redacted_params(
    api: AnyApi, group: AnyGroup, endpoint: AnyEndpoint
) -> tuple[str, ...]:
    """The path params ``RedactedNames`` declares on ``api``, ``group`` and ``endpoint``, and
    those ``endpoint``'s schema holds a ``Redacted`` under."""
    params: list[str] = []
    for annotated in (api.annotations, group.annotations, endpoint.annotations):
        found = annotated.get_option(RedactedNames)
        if found is not None:
            params.extend(redacted_param_names(found.value.get("params", ())))
    keys = redacted_keys(endpoint.params)
    return (*params, *(_path.all_params(endpoint.path) if keys is None else keys))


@dataclass(frozen=True, slots=True)
class SlotParseOptions:
    """The parse options of each part of a request and response."""

    params: SchemaParseOptions
    query: SchemaParseOptions
    headers: SchemaParseOptions
    payload: SchemaParseOptions
    success: SchemaParseOptions
    error: SchemaParseOptions


def get_slot_parse_options(annotations: Context[Any]) -> SlotParseOptions:
    """Each slot's options: its own annotation, else ``ParseOptions``."""
    fallback = annotations.get_option(ParseOptions)
    default: SchemaParseOptions = {} if fallback is None else fallback.value

    def slot(tag: type[Tag[SchemaParseOptions]]) -> SchemaParseOptions:
        found = annotations.get_option(tag)
        return default if found is None else found.value

    return SlotParseOptions(
        params=slot(ParamsParseOptions),
        query=slot(QueryParseOptions),
        headers=slot(HeadersParseOptions),
        payload=slot(PayloadParseOptions),
        success=slot(SuccessParseOptions),
        error=slot(ErrorParseOptions),
    )


__all__ = [
    "AdditionalSchemas",
    "AnyApi",
    "ApiServing",
    "ApiWith",
    "EndpointRedactedNames",
    "ErrorParseOptions",
    "HeadersParseOptions",
    "HttpApi",
    "ParamsParseOptions",
    "ParseOptions",
    "PayloadParseOptions",
    "QueryParseOptions",
    "RedactedNames",
    "RedactedNamesOptions",
    "ReflectedEndpoint",
    "SlotParseOptions",
    "SuccessParseOptions",
    "api_of",
    "endpoint_redacted_names",
    "endpoint_redacted_params",
    "get_slot_parse_options",
    "reflect",
]
