"""An MCP server (Effect's ``McpServer``): tools, resources, resource
templates, prompts and completions served to MCP clients over stdio or
Streamable HTTP.

Register what the server offers with layers (``toolkit``, ``tool_source``,
``resource``, ``resource_template``, ``prompt``, ``skill``), which need the
``McpServer``, or effects (``register_*``), and give them to a transport
layer::

    app = mcp_server.toolkit(NotesToolkit).pipe(layer.provide(NotesToolkit.to_layer(...)))
    server = mcp_server.layer_stdio(
        name="notes", version="1.0.0", protocols=(mcp_protocol.v2025_11_25,), registrations=app
    )
    server.pipe(layer.provide(stdio.layer)).launch()

``middleware`` and ``visibility`` run around the requests of the
registrations their layers are provided to. A handler runs with the request's
``McpRequestContext`` and ``McpServerClient``; ``elicit`` asks the client's
user for input and ``McpServerService.notify`` sends notifications.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, Literal, LiteralString, Never

from pyfect import byte_size
from pyfect._core import Effect
from pyfect._layer_core import fork_or_create, require_layer
from pyfect._public import publish
from pyfect.ai import mcp_schema as _schema
from pyfect.ai._mcp import cache_hints as _cache_hints
from pyfect.ai._mcp import http as _http
from pyfect.ai._mcp import rpc_protocol as _rpc_protocol
from pyfect.ai._mcp import sessions as _sessions
from pyfect.ai._mcp import stdio as _stdio
from pyfect.ai._mcp.cache_hints import CacheHint, CacheHints
from pyfect.ai._mcp.core import (
    McpServer,
    McpServerService,
    PromptEntry,
    RequestServices,
    ResourceEntry,
    ResourceTemplateEntry,
    ToolEntry,
    ToolSourceEntry,
)
from pyfect.ai._mcp.dispatch import ServerInfo
from pyfect.ai._mcp.invoke import (
    MiddlewareMethod,
    MiddlewareOptions,
    MiddlewareSuccess,
    RequestRejected,
    ResourceNotFound,
)
from pyfect.ai._mcp.middleware import (
    Middleware,
    MiddlewareFunction,
    VisibilityCheck,
    middleware,
    visibility,
)
from pyfect.ai._mcp.register import (
    INTERNAL_TOOL_ERROR_MESSAGE,
    CompletionFunction,
    ResourceContent,
    ToolContent,
    UriTemplate,
    client_capabilities,
    elicit,
    register_prompt,
    register_resource,
    register_resource_template,
    register_toolkit,
    tool_content,
    uri_template,
)
from pyfect.ai._mcp.register_skill import register_skill
from pyfect.ai._mcp.register_tool_source import ToolSourceCall, register_tool_source
from pyfect.ai._mcp.routing_header import decode_routing_header
from pyfect.ai._mcp.skills import SkillFile, SkillFileInput
from pyfect.ai.mcp_protocol import AnyProtocolAdapter, ProtocolAdapter, make_registry
from pyfect.ai.mcp_schema import CompletionContext, Icon, PromptMessage, Role
from pyfect.ai.skill import Skill
from pyfect.ai.toolkit import Handlers, Toolkit
from pyfect.context import Context
from pyfect.duration import Input as DurationInput
from pyfect.effect import context as fx_context
from pyfect.effect import current_fiber, fail, gen, provide_context, provide_service, succeed
from pyfect.errors import IllegalArgumentError
from pyfect.http.router import HttpRouter
from pyfect.layer import Layer, effect_discard, provide, provide_merge
from pyfect.layer import effect as layer_effect
from pyfect.layer import succeed as layer_succeed
from pyfect.logger import LogToStderr
from pyfect.platform_error import PlatformError
from pyfect.rpc.serialization import DEFAULT_MAX_BUFFER_SIZE, MaxBufferSize
from pyfect.rpc.server import OnStdinEnd, ServerProtocol
from pyfect.rpc.server._stdio import end_server
from pyfect.schema import Codec
from pyfect.scope import Scope
from pyfect.stdio import Stdio


@gen
def _make():
    context = yield from fx_context()
    return McpServerService(fork_or_create(context, fresh=(layer,)), (yield from Scope()))


def make() -> Effect[McpServerService, Never, Scope]:
    """A server with nothing registered (Effect's ``McpServer.make``). Its scope holds the
    ``registrations`` that ``run_stdio`` builds into it."""
    return _make


layer: Layer[McpServer] = layer_effect(McpServer, make())
"""The ``McpServer`` the registration layers and the transports share."""


def _info(
    name: str,
    version: str,
    *,
    title: str | None,
    description: str | None,
    website_url: str | None,
    icons: Sequence[Icon],
    instructions: str | None,
    extensions: Mapping[str, Any] | None,
    cache_hints: CacheHints | None,
) -> Effect[ServerInfo, IllegalArgumentError]:
    return _cache_hints.parse(cache_hints).map(
        lambda ttls: ServerInfo(
            name=name,
            version=version,
            title=title,
            description=description,
            website_url=website_url,
            icons=tuple(icons),
            instructions=instructions,
            extensions=extensions,
            cache_hints=ttls,
        )
    )


def _require_registrations(registrations: object) -> None:
    if registrations is not None:
        require_layer(registrations, "registrations")


def _serving[RE, RR](
    routes: Effect[None, IllegalArgumentError, Any],
    registrations: Layer[Any, RE, RR] | None,
) -> Layer[McpServer, Any, Any]:
    """A transport's layer: ``registrations`` built first, then the routes,
    sharing one ``McpServer``."""
    served: Layer[Never, Any, Any] = effect_discard(routes)
    if registrations is not None:
        served = served.pipe(provide(registrations))
    return served.pipe(provide_merge(layer))


def _registered[RE, RR](
    session: Effect[None, IllegalArgumentError | PlatformError, McpServer | Stdio],
    registrations: Layer[Any, RE, RR],
) -> Effect[None, Any, Any]:
    """``session`` with ``registrations`` built first. They belong to the server, not to the
    session: a server builds one layer once, and releases it when its own scope closes."""

    @gen
    def run():
        server = yield from McpServer()
        itself = succeed(Context({McpServer: server}))
        # Registrations that provide ``layer`` themselves must reach this server.
        yield from server.memo_map.get_or_else_memoize(layer, server.scope, lambda _, __: itself)
        built = yield from registrations.build_with_memo_map(server.memo_map, server.scope)
        yield from session.pipe(provide_context(built))

    return run


def run_stdio[RE = Never, RR = Never](
    *,
    name: str,
    version: str,
    protocols: Sequence[AnyProtocolAdapter],
    title: str | None = None,
    description: str | None = None,
    website_url: str | None = None,
    icons: Sequence[Icon] = (),
    instructions: str | None = None,
    extensions: Mapping[str, Any] | None = None,
    cache_hints: CacheHints | None = None,
    registrations: Layer[Any, RE, RR | McpServer | RequestServices] | None = None,
    on_stdin_end: OnStdinEnd = "drain",
    max_buffer_size: MaxBufferSize = DEFAULT_MAX_BUFFER_SIZE,
) -> Effect[None, IllegalArgumentError | PlatformError | RE, McpServer | Stdio | RR]:
    """Serve the client on standard input and output and return once its
    input ends and its requests are answered, so ``run_main`` exits 0.
    ``protocols`` are the revisions spoken, the first the one offered to a
    client asking for another. ``registrations`` are built before the first
    request is read, once per ``McpServer``, which keeps them until its own
    scope closes. With ``on_stdin_end="interrupt"`` the end of
    input writes what is queued, ends the output and interrupts the requests
    still running, answering none of them: with the default ``"drain"``, a
    handler that never completes keeps the server running. An input line of
    more than ``max_buffer_size`` bytes is answered with a parse error."""
    _require_registrations(registrations)
    info = _info(
        name,
        version,
        title=title,
        description=description,
        website_url=website_url,
        icons=icons,
        instructions=instructions,
        extensions=extensions,
        cache_hints=cache_hints,
    )

    @gen
    def run():
        served = yield from info
        registry = yield from make_registry(protocols)
        session = _stdio.serve(
            served, registry, on_stdin_end=on_stdin_end, max_buffer_size=max_buffer_size
        )
        yield from session if registrations is None else _registered(session, registrations)

    return run.pipe(provide_service(LogToStderr, True))


def layer_stdio[RE = Never, RR = Never](
    *,
    name: str,
    version: str,
    protocols: Sequence[AnyProtocolAdapter],
    title: str | None = None,
    description: str | None = None,
    website_url: str | None = None,
    icons: Sequence[Icon] = (),
    instructions: str | None = None,
    extensions: Mapping[str, Any] | None = None,
    cache_hints: CacheHints | None = None,
    registrations: Layer[Any, RE, RR | McpServer | RequestServices] | None = None,
    on_stdin_end: OnStdinEnd = "drain",
    max_buffer_size: MaxBufferSize = DEFAULT_MAX_BUFFER_SIZE,
) -> Layer[McpServer, IllegalArgumentError | RE, Stdio | RR]:
    """``run_stdio`` in the background of a layer providing the
    ``McpServer``. As in Effect, the fiber that built the layer is interrupted
    when the server ends: ``.launch()`` ends at the end of input, and
    ``run_main`` exits 0. When standard input or output fails, that is
    logged to standard error and the exit code is 1. ``registrations``
    are built before the server starts. ``on_stdin_end`` and
    ``max_buffer_size`` are ``run_stdio``'s."""
    _require_registrations(registrations)
    running = run_stdio(
        name=name,
        version=version,
        protocols=protocols,
        title=title,
        description=description,
        website_url=website_url,
        icons=icons,
        instructions=instructions,
        extensions=extensions,
        cache_hints=cache_hints,
        on_stdin_end=on_stdin_end,
        max_buffer_size=max_buffer_size,
    )

    @gen
    def started():
        yield from make_registry(protocols)
        yield from _cache_hints.parse(cache_hints)
        builder = yield from current_fiber()
        yield from running.on_exit(lambda exit: end_server(builder, exit)).ignore().fork_scoped()

    # Standard output is the protocol's, also while ``registrations`` build.
    return _serving(started, registrations).pipe(provide(layer_succeed(LogToStderr, True)))


def run(
    *,
    name: str,
    version: str,
    protocols: Sequence[AnyProtocolAdapter],
    title: str | None = None,
    description: str | None = None,
    website_url: str | None = None,
    icons: Sequence[Icon] = (),
    instructions: str | None = None,
    extensions: Mapping[str, Any] | None = None,
    cache_hints: CacheHints | None = None,
) -> Effect[Never, IllegalArgumentError, McpServer | ServerProtocol]:
    """Serve every client of the RPC ``ServerProtocol`` in the context (a
    custom transport; Effect's ``McpServer.run``), each a session keyed by
    the protocol's client id. A protocol without ``supports_notifications``
    serves no subscriptions: 2026-07-28 discovery advertises no list changes,
    ``subscriptions/listen`` is method not found, and no notifications are
    sent."""
    info = _info(
        name,
        version,
        title=title,
        description=description,
        website_url=website_url,
        icons=icons,
        instructions=instructions,
        extensions=extensions,
        cache_hints=cache_hints,
    )
    return info.flat_map(
        lambda served: make_registry(protocols).flat_map(
            lambda registry: _rpc_protocol.serve(served, registry)
        )
    )


def layer_rpc_protocol[RE = Never, RR = Never](
    *,
    name: str,
    version: str,
    protocols: Sequence[AnyProtocolAdapter],
    title: str | None = None,
    description: str | None = None,
    website_url: str | None = None,
    icons: Sequence[Icon] = (),
    instructions: str | None = None,
    extensions: Mapping[str, Any] | None = None,
    cache_hints: CacheHints | None = None,
    registrations: Layer[Any, RE, RR | McpServer | RequestServices] | None = None,
) -> Layer[McpServer, IllegalArgumentError | RE, ServerProtocol | RR]:
    """``run`` in the background of a layer providing the ``McpServer``
    (Effect's ``McpServer.layer``): the server over the RPC
    ``ServerProtocol`` the layer is given. ``registrations`` are built
    before the server reads its first message."""
    _require_registrations(registrations)
    running = run(
        name=name,
        version=version,
        protocols=protocols,
        title=title,
        description=description,
        website_url=website_url,
        icons=icons,
        instructions=instructions,
        extensions=extensions,
        cache_hints=cache_hints,
    )

    @gen
    def started():
        yield from make_registry(protocols)
        yield from _cache_hints.parse(cache_hints)
        yield from running.fork_scoped()

    return _serving(started, registrations)


def layer_http[RE = Never, RR = Never](
    *,
    name: str,
    version: str,
    path: str,
    protocols: Sequence[AnyProtocolAdapter],
    title: str | None = None,
    description: str | None = None,
    website_url: str | None = None,
    icons: Sequence[Icon] = (),
    instructions: str | None = None,
    extensions: Mapping[str, Any] | None = None,
    allowed_origins: Sequence[str] | None = None,
    allow_session_termination: bool = False,
    allow_subscriptions: bool = True,
    max_sessions: int | Literal["unbounded"] = _sessions.DEFAULT_MAX_SESSIONS,
    session_idle_timeout: DurationInput = _sessions.DEFAULT_IDLE_TIMEOUT,
    max_message_bytes: byte_size.Input = _sessions.DEFAULT_MAX_MESSAGE_BYTES,
    max_initialize_bytes: byte_size.Input = _sessions.DEFAULT_MAX_INITIALIZE_BYTES,
    cache_hints: CacheHints | None = None,
    registrations: Layer[Any, RE, RR | McpServer | RequestServices] | None = None,
) -> Layer[McpServer, IllegalArgumentError | RE, HttpRouter | RR]:
    """Serve MCP's Streamable HTTP transport at ``path`` of the router.

    A request with an ``Origin`` header not in ``allowed_origins`` is
    refused (403); one without an ``Origin`` is served. With
    ``allow_session_termination`` a client ends its session with DELETE.
    At ``max_sessions``, an ``initialize`` ends the idle session unused for
    the longest, whose id then gets 404; one still answering a POST is never
    ended, so with none idle the limit is exceeded until a later
    ``initialize``. A session idle for ``session_idle_timeout`` ends too;
    a message larger than ``max_message_bytes``, or an ``initialize``
    larger than ``max_initialize_bytes`` (64 KiB), gets 413. With
    ``allow_subscriptions=False``, 2026-07-28 discovery advertises no list
    changes and ``subscriptions/listen`` is method not found; earlier
    revisions are unchanged. ``registrations`` are built before the routes."""
    _require_registrations(registrations)
    info = _info(
        name,
        version,
        title=title,
        description=description,
        website_url=website_url,
        icons=icons,
        instructions=instructions,
        extensions=extensions,
        cache_hints=cache_hints,
    )

    @gen
    def routes():
        parsed = yield from _sessions.limits(
            max_sessions, session_idle_timeout, max_message_bytes, max_initialize_bytes
        )
        registry = yield from make_registry(protocols)
        yield from _http.serve(
            (yield from info),
            registry,
            path=path,
            allowed_origins=allowed_origins,
            allow_session_termination=allow_session_termination,
            limits=parsed,
            allow_subscriptions=allow_subscriptions,
        )

    return _serving(routes, registrations)


def layer_http_request_scoped[RE = Never, RR = Never](
    *,
    name: str,
    version: str,
    path: str,
    protocols: Sequence[ProtocolAdapter[Literal["2026-07-28"]]],
    title: str | None = None,
    description: str | None = None,
    website_url: str | None = None,
    icons: Sequence[Icon] = (),
    instructions: str | None = None,
    extensions: Mapping[str, Any] | None = None,
    allowed_origins: Sequence[str] | None = None,
    max_message_bytes: byte_size.Input = _sessions.DEFAULT_MAX_MESSAGE_BYTES,
    cache_hints: CacheHints | None = None,
    registrations: Layer[Any, RE, RR | McpServer | RequestServices] | None = None,
) -> Layer[McpServer, IllegalArgumentError | RE, HttpRouter | RR]:
    """Serve sessionless MCP at ``path`` with each POST's execution belonging
    to that request: nothing keeps running after its response, and handlers see
    the request's services over the layer's. Sessionful revisions are refused
    (``IllegalArgumentError``, for an untyped caller).

    Tools, resources, prompts, completions, ``InputRequired`` round trips and
    a request's own progress and logs work as in ``layer_http``. There are no
    subscriptions (discovery advertises no list changes, ``subscriptions/listen``
    is method not found) or broadcast notifications, and DELETE gets 405."""
    _require_registrations(registrations)
    info = _info(
        name,
        version,
        title=title,
        description=description,
        website_url=website_url,
        icons=icons,
        instructions=instructions,
        extensions=extensions,
        cache_hints=cache_hints,
    )
    sessionful: tuple[AnyProtocolAdapter, ...] = tuple(p for p in protocols if not p.is_stateless)
    if sessionful:
        version_name = sessionful[0].protocol_version
        refused = IllegalArgumentError(
            "McpServer.layer_http_request_scoped does not support the sessionful "
            f"MCP protocol {version_name}"
        )
        return _serving(fail(refused), registrations)

    @gen
    def routes():
        parsed = yield from _sessions.limits(
            _sessions.DEFAULT_MAX_SESSIONS, _sessions.DEFAULT_IDLE_TIMEOUT, max_message_bytes
        )
        registry = yield from make_registry(protocols)
        yield from _http.serve(
            (yield from info),
            registry,
            path=path,
            allowed_origins=allowed_origins,
            allow_session_termination=False,
            limits=parsed,
            allow_subscriptions=False,
            request_services=True,
        )

    return _serving(routes, registrations)


def toolkit[N: LiteralString, RP, HE, R](
    toolkit: Toolkit[N, RP, HE, R],
    *,
    content: Iterable[ToolContent[N]] = (),
) -> Layer[Never, Never, McpServer | Handlers[N] | R]:
    """A layer registering ``toolkit`` (see ``register_toolkit``). It needs
    the ``McpServer``: pass it to a transport as ``registrations``, or
    provide the transport to it."""
    return effect_discard(register_toolkit(toolkit, content=content))


def tool_source[RR = Never](
    *,
    list: Effect[Sequence[_schema.Tool], _schema.McpError, RR],
    call: ToolSourceCall[RR],
    owns: Callable[[str], bool] | None = None,
) -> Layer[Never, Never, McpServer | RR]:
    """A layer registering a tool source (see ``register_tool_source``).
    The services ``list`` and ``call`` read are per request: provide them
    with MCP middleware, and close over those the source is built with."""
    return effect_discard(register_tool_source(list=list, call=call, owns=owns))


def resource[E = Never, R = Never](
    *,
    uri: str,
    name: str,
    content: Effect[ResourceContent, E, R],
    title: str | None = None,
    description: str | None = None,
    mime_type: str | None = None,
    audience: Sequence[Role] | None = None,
    priority: float | None = None,
    annotations: Context[Never] | None = None,
) -> Layer[Never, Never, McpServer | R]:
    """A layer registering a resource (see ``register_resource``)."""
    registered = register_resource(
        uri=uri,
        name=name,
        content=content,
        title=title,
        description=description,
        mime_type=mime_type,
        audience=audience,
        priority=priority,
        annotations=annotations,
    )
    return effect_discard(registered)


def resource_template[*Ts, E = Never, R = Never](
    template: UriTemplate[*Ts],
    *,
    name: str,
    content: Callable[[str, *Ts], Effect[ResourceContent, E, R]],
    completion: Mapping[str, CompletionFunction] | None = None,
    title: str | None = None,
    description: str | None = None,
    mime_type: str | None = None,
    audience: Sequence[Role] | None = None,
    priority: float | None = None,
    annotations: Context[Never] | None = None,
) -> Layer[Never, Never, McpServer | R]:
    """A layer registering a resource template (see
    ``register_resource_template``)."""
    registered = register_resource_template(
        template,
        name=name,
        content=content,
        completion=completion,
        title=title,
        description=description,
        mime_type=mime_type,
        audience=audience,
        priority=priority,
        annotations=annotations,
    )
    return effect_discard(registered)


def prompt[P = Mapping[str, Never], E = Never, R = Never](
    *,
    name: str,
    content: Callable[[P], Effect[Sequence[PromptMessage] | str, E, R]],
    parameters: Codec[P, Any, Any, Any] | None = None,
    completion: Mapping[str, CompletionFunction] | None = None,
    title: str | None = None,
    description: str | None = None,
    annotations: Context[Never] | None = None,
) -> Layer[Never, Never, McpServer | R]:
    """A layer registering a prompt (see ``register_prompt``)."""
    registered = register_prompt(
        name=name,
        content=content,
        parameters=parameters,
        completion=completion,
        title=title,
        description=description,
        annotations=annotations,
    )
    return effect_discard(registered)


def skill(
    uri: str,
    files: Mapping[str, SkillFileInput] | Skill,
    *,
    annotations: Context[Never] | None = None,
) -> Layer[Never, IllegalArgumentError, McpServer]:
    """A layer registering an Agent Skill (see ``register_skill``)::

    refunds = mcp_server.skill(
        "skill://billing/refunds/SKILL.md",
        {
            "SKILL.md": "---\nname: refunds\ndescription: Process refunds\n---\n",
            "references/policy.md": "Refunds above CHF 500 need approval.\n",
        },
    )

    ``files`` may instead be a ``pyfect.ai.skill.Skill``.
    """
    return effect_discard(register_skill(uri, files, annotations=annotations))


def decode_name_header(value: str) -> str | None:
    """An ``Mcp-Name`` header's name, base64-wrapped or not; ``None`` when
    malformed. For ``HttpRouter`` middleware identifying the tool, prompt or
    resource a 2026-07-28 request targets (earlier revisions name it only in
    the JSON-RPC body)."""
    return decode_routing_header(value)


__all__ = [
    "INTERNAL_TOOL_ERROR_MESSAGE",
    "CacheHint",
    "CacheHints",
    "CompletionContext",
    "CompletionFunction",
    "IllegalArgumentError",
    "McpServer",
    "McpServerService",
    "Middleware",
    "MiddlewareFunction",
    "MiddlewareMethod",
    "MiddlewareOptions",
    "MiddlewareSuccess",
    "OnStdinEnd",
    "PlatformError",
    "PromptEntry",
    "RequestRejected",
    "ResourceContent",
    "ResourceEntry",
    "ResourceNotFound",
    "ResourceTemplateEntry",
    "SkillFile",
    "SkillFileInput",
    "ToolContent",
    "ToolEntry",
    "ToolSourceCall",
    "ToolSourceEntry",
    "UriTemplate",
    "VisibilityCheck",
    "client_capabilities",
    "decode_name_header",
    "elicit",
    "layer",
    "layer_http",
    "layer_http_request_scoped",
    "layer_rpc_protocol",
    "layer_stdio",
    "make",
    "middleware",
    "prompt",
    "register_prompt",
    "register_resource",
    "register_resource_template",
    "register_skill",
    "register_tool_source",
    "register_toolkit",
    "resource",
    "resource_template",
    "run",
    "run_stdio",
    "skill",
    "tool_content",
    "tool_source",
    "toolkit",
    "uri_template",
    "visibility",
]

publish(globals())
