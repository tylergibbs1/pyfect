"""The registrations of an MCP server and its notification hub.

``McpServerService`` holds the tools, resources, templates and prompts
handlers registered, answers them for a request (``call_tool``, ...), and
delivers server notifications to the connected ``Peer`` s that the
transports register and to the ``subscriptions/listen`` streams.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Never, Protocol, cast

from pyfect._all import all as all_effects
from pyfect._core import Effect
from pyfect._layer_core import MemoMap
from pyfect.ai._mcp import skills
from pyfect.ai._mcp.invoke import (
    HIDDEN,
    AnyMiddlewareFn,
    Invoke,
    ListMethod,
    RequestOutbound,
    RequestRejected,
    ResourceNotFound,
    unwrap_rejected,
)
from pyfect.ai._mcp.skills import SkillCatalog, SkillRegistration
from pyfect.ai._mcp.subscriptions import Event, Presence
from pyfect.ai.mcp_schema import (
    CallToolParams,
    CallToolResult,
    ClientProfile,
    CompleteParams,
    CompleteResult,
    CompletionContext,
    EnabledWhen,
    GetPromptResult,
    InputRequired,
    InternalError,
    InvalidParams,
    JsonObject,
    McpError,
    McpRequestContext,
    McpServerClient,
    Prompt,
    ReadResourceResult,
    RequestContext,
    Resource,
    ResourceTemplate,
    ServerClient,
    Tool,
)
from pyfect.context import Context, Tag
from pyfect.deferred import Deferred
from pyfect.effect import (
    catch_tag,
    die,
    fail,
    gen,
    provide_service,
    service_option,
    succeed,
    suspend,
    sync,
)
from pyfect.errors import IllegalArgumentError, NoSuchElementException
from pyfect.pubsub import Atomic, PubSub, Subscription
from pyfect.scope import CloseableScope, Scope

type RequestServices = McpRequestContext | McpServerClient
"""What a handler is given by the request it serves."""

type NotificationMethod = Literal[
    "notifications/message",
    "notifications/progress",
    "notifications/cancelled",
    "notifications/resources/updated",
    "notifications/resources/list_changed",
    "notifications/tools/list_changed",
    "notifications/prompts/list_changed",
]

_REQUEST_NOTIFICATIONS = frozenset({"notifications/message", "notifications/progress"})
_LIST_CHANGES = frozenset(
    {
        "notifications/resources/list_changed",
        "notifications/tools/list_changed",
        "notifications/prompts/list_changed",
    }
)
SUBSCRIPTION_EVENTS = _LIST_CHANGES | {"notifications/resources/updated"}
_NO_CLIENT_INPUT = "Client input is not supported by this MCP protocol"

type CompletionHandler = Callable[
    [str, CompletionContext], Effect[CompleteResult, InternalError, RequestServices]
]

_VOID: Effect[None] = succeed(None)


def _copied[T](value: T) -> T:
    """``value`` with its dicts, lists and tuples copied at every depth: a
    descriptor is listed as it was added, whatever its owner changes later."""
    source: object = value
    if isinstance(source, dict):
        items = cast("dict[object, object]", source).items()
        return cast("T", {key: _copied(item) for key, item in items})
    if isinstance(source, list):
        return cast("T", [_copied(item) for item in cast("list[object]", source)])
    if type(source) is tuple:
        return cast("T", tuple(_copied(item) for item in cast("tuple[object, ...]", source)))
    return value


@dataclass(frozen=True, slots=True)
class ToolEntry:
    """A tool registered on an MCP server: its definition, annotations, handler and services."""

    tool: Tool
    annotations: Context[Any]
    handle: Callable[
        [JsonObject | None],
        Effect[CallToolResult | InputRequired, InvalidParams | InternalError, RequestServices],
    ]
    """Invalid input is ``InvalidParams``, a failed execution ``InternalError``;
    ``InputRequired`` asks a 2026-07-28 client to retry with input."""
    services: Context[Any] | None = None
    """The context it was registered in: its services, under the request's,
    and its MCP middleware (Effect's ``services``)."""


@dataclass(frozen=True, slots=True)
class ToolSourceEntry:
    """Tools listed and called per request (Effect's tool source): ``list``
    runs on every ``tools/list``, ``call`` serves the names ``owns`` accepts
    (every name when ``None``) that no tool is registered under, failing
    with ``NoSuchElementException`` for one it does not know."""

    list: Effect[Sequence[Tool], McpError, Any]
    call: Callable[
        [str, JsonObject],
        Effect[
            CallToolResult | InputRequired,
            InvalidParams | InternalError | NoSuchElementException,
            Any,
        ],
    ]
    owns: Callable[[str], bool] | None = None
    services: Context[Any] | None = None
    """The context it was registered in, as ``ToolEntry.services``."""


@dataclass(frozen=True, slots=True)
class _Source:
    entry: ToolSourceEntry
    invoke: Invoke

    def owns(self, name: str) -> bool:
        owns = self.entry.owns
        return owns is None or bool(owns(name))


@dataclass(frozen=True, slots=True)
class ResourceEntry:
    """A fixed-URI resource registered on an MCP server, with the effect that reads it."""

    resource: Resource
    annotations: Context[Any]
    handle: Effect[ReadResourceResult, McpError, RequestServices]
    services: Context[Any] | None = None


@dataclass(frozen=True, slots=True)
class ResourceTemplateEntry:
    """A URI-template resource registered on an MCP server: its matcher, completions and reader."""

    template: ResourceTemplate
    annotations: Context[Any]
    match: Callable[[str], Mapping[str, str] | None]
    completions: Mapping[str, CompletionHandler]
    handle: Callable[
        [str, Mapping[str, str]], Effect[ReadResourceResult, McpError, RequestServices]
    ]
    services: Context[Any] | None = None


@dataclass(frozen=True, slots=True)
class PromptEntry:
    """A prompt registered on an MCP server, with its argument completions and handler."""

    prompt: Prompt
    annotations: Context[Any]
    completions: Mapping[str, CompletionHandler]
    handle: Callable[
        [Mapping[str, str]], Effect[GetPromptResult | InputRequired, McpError, RequestServices]
    ]
    services: Context[Any] | None = None


@dataclass(frozen=True, slots=True)
class _Completion:
    """A completion handler, run as a request of its prompt or template."""

    handler: CompletionHandler
    invoke: Invoke
    target: str
    """The prompt name or URI template middleware sees."""


@dataclass(slots=True)
class _Notification:
    """A server notification. Later list changes of its kind join one still
    waiting for its window to end, so its revision is the newest one's."""

    method: str
    body: JsonObject
    revision: int | None = None
    origins: dict[int, Deferred[None]] = field(default_factory=dict[int, Deferred[None]])
    """The clients whose requests made it, each with its copy's delivery."""

    def delivery_to(self, origin: int | None) -> Effect[None]:
        """What a request of client ``origin`` waits for (nothing outside one)."""
        if origin is None:
            return _VOID
        return self.origins.setdefault(origin, Deferred[None]()).wait()


@dataclass(slots=True)
class _Revision:
    """The list change count, in an object of its own, so a copy of the
    service that overrides a method (``copy.copy``) counts with it."""

    value: int = 0


class Peer(Protocol):
    """A connected client a transport registered."""

    @property
    def client_id(self) -> int: ...

    def deliver(self, method: str, params: JsonObject, revision: int | None = None) -> Effect[None]:
        """Queue a notification (the peer drops one it does not want, and one
        that says the same as another still queued). A list change carries its
        ``revision``: a peer drops one from before it initialized."""
        ...

    @property
    def settled(self) -> Effect[None]:
        """Wait until the client took what is queued now."""
        ...


def _visible(annotations: Context[Any], context: RequestContext) -> bool:
    found, enabled = annotations.lookup(EnabledWhen)
    if not found:
        return True
    profile = ClientProfile(
        context.protocol_version, context.client_capabilities, context.client_info
    )
    return bool(enabled(profile))


def _with_annotation_title(tool: Tool) -> Tool:
    """A copy of a sourced tool, titled with its annotations' title when it has none."""
    copied = _copied(tool)
    if "title" not in copied:
        title = (copied.get("annotations") or {}).get("title")
        if title is not None:
            copied["title"] = title
    return copied


def request_context_of(client: ServerClient) -> RequestContext:
    return RequestContext(
        client.client_id,
        client.protocol_version,
        client.client_capabilities,
        client.client_info,
        client.request_metadata,
    )


def _with_request[A, E](
    f: Callable[[RequestContext], Effect[A, E, RequestServices]],
) -> Effect[A, E, McpServerClient]:
    """``f`` for the current session's request, given its request context."""

    @gen
    def run():
        client = yield from McpServerClient()
        context = request_context_of(client)
        return (yield from f(context).pipe(provide_service(McpRequestContext, context)))

    return run


class McpServerService:
    """Effect's ``McpServer`` service: what a server offers and its
    notifications (see ``pyfect.ai.mcp_server``)."""

    def __init__(self, memo_map: MemoMap, scope: CloseableScope) -> None:
        self.memo_map = memo_map
        """Shares the builds of ``run_stdio``'s ``registrations``, which ``scope`` holds: their
        handlers stay registered after a session ends."""
        self.scope = scope
        self._tools: dict[str, ToolEntry] = {}
        self._resources: dict[str, ResourceEntry] = {}
        self._templates: dict[str, ResourceTemplateEntry] = {}
        self._prompts: dict[str, PromptEntry] = {}
        self.skills = SkillCatalog()
        self._completions: dict[str, _Completion] = {}
        self._invokes: dict[tuple[str, str], Invoke] = {}
        self.global_middleware: list[AnyMiddlewareFn] = []
        """The middleware of every request (``Middleware.layer_global``)."""
        self._peers: dict[int, Peer] = {}
        self._ids = itertools.count(1)
        self._events = PubSub[Event](Atomic(None, None), "dropping")
        self._sources: list[_Source] = []
        self._revision = _Revision()
        self._pending_changes: dict[str, _Notification] = {}

    # --- registrations -----------------------------------------------------------------

    @property
    def tools(self) -> tuple[ToolEntry, ...]:
        """Every registered tool, in registration order, hidden or not."""
        return tuple(self._tools.values())

    @property
    def resources(self) -> tuple[ResourceEntry, ...]:
        """Every registered resource (skill files included), in registration
        order, hidden or not."""
        return tuple(self._resources.values())

    @property
    def resource_templates(self) -> tuple[ResourceTemplateEntry, ...]:
        """Every registered resource template, in registration order, hidden
        or not."""
        return tuple(self._templates.values())

    @property
    def prompts(self) -> tuple[PromptEntry, ...]:
        """Every registered prompt, in registration order, hidden or not."""
        return tuple(self._prompts.values())

    def _invoke(self, kind: str, key: str, services: Context[Any] | None) -> Invoke:
        invoke = Invoke.make(services, self.global_middleware)
        self._invokes[kind, key] = invoke
        return invoke

    def add_tool(self, entry: ToolEntry) -> Effect[None]:
        """Add (or replace, by name) a tool."""
        name = entry.tool["name"]

        def add() -> None:
            self._tools[name] = replace(entry, tool=_copied(entry.tool))
            self._invoke("tool", name, entry.services)

        return sync(add).and_then(self.notify("notifications/tools/list_changed"))

    def add_tool_source(self, entry: ToolSourceEntry) -> Effect[None]:
        """Add a tool source, after those added before it: a name goes to
        the first source that owns it, and a registered tool's name to no
        source."""

        def add() -> None:
            self._sources.append(
                _Source(entry, Invoke.make(entry.services, self.global_middleware))
            )

        return sync(add).and_then(self.notify("notifications/tools/list_changed"))

    def add_resource(self, entry: ResourceEntry) -> Effect[None]:
        """Add (or replace, by URI) a resource. A file of a registered skill
        is not replaced: that is a defect."""
        return self._add_resource(entry, skill_file=False)

    def _add_resource(self, entry: ResourceEntry, *, skill_file: bool) -> Effect[None]:
        uri = entry.resource["uri"]

        # Checking skill ownership and the write happen in one step, so a
        # skill cannot claim the URI in between.
        def add() -> Effect[None]:
            if not skill_file and self.skills.owns_file(uri):
                return die(IllegalArgumentError(f"Resource {uri} is a file of a registered skill"))
            self._resources[uri] = replace(entry, resource=_copied(entry.resource))
            self._invoke("resource", uri, entry.services)
            return self.notify("notifications/resources/list_changed")

        return suspend(add)

    def add_skill(
        self, registration: SkillRegistration, files: Sequence[ResourceEntry]
    ) -> Effect[None, IllegalArgumentError]:
        """Register a skill: claim its files, then serve them as resources."""

        def claim() -> Effect[None, IllegalArgumentError]:
            refused = self.skills.register(registration, self._resources)
            return succeed(None) if refused is None else fail(refused)

        @gen
        def run():
            yield from suspend(claim)
            for entry in files:
                yield from self._add_resource(entry, skill_file=True)

        return run

    def add_resource_template(self, entry: ResourceTemplateEntry) -> Effect[None]:
        """Add (or replace, by URI template) a resource template and its
        completions."""
        uri_template = entry.template["uriTemplate"]

        def add() -> None:
            self._templates[uri_template] = replace(entry, template=_copied(entry.template))
            invoke = self._invoke("template", uri_template, entry.services)
            for name, handler in entry.completions.items():
                key = f"resource/{uri_template}/{name}"
                self._completions[key] = _Completion(handler, invoke, uri_template)

        return sync(add).and_then(self.notify("notifications/resources/list_changed"))

    def add_prompt(self, entry: PromptEntry) -> Effect[None]:
        """Add (or replace, by name) a prompt and its completions."""
        name = entry.prompt["name"]

        def add() -> None:
            self._prompts[name] = replace(entry, prompt=_copied(entry.prompt))
            invoke = self._invoke("prompt", name, entry.services)
            for argument, handler in entry.completions.items():
                self._completions[f"prompt/{name}/{argument}"] = _Completion(handler, invoke, name)

        return sync(add).and_then(self.notify("notifications/prompts/list_changed"))

    @property
    def has_registrations(self) -> Presence:
        """Whether there are tools (or tool sources), resources (or
        templates) and prompts."""
        return Presence(
            bool(self._tools or self._sources),
            bool(self._resources or self._templates),
            bool(self._prompts),
            self.skills.present,
        )

    # --- serving -----------------------------------------------------------------------

    def _listed[D](
        self,
        method: ListMethod,
        kind: str,
        entries: Mapping[str, Any],
        descriptor: Callable[[Any], D],
        context: RequestContext,
    ) -> Effect[list[D], RequestRejected, McpRequestContext]:
        """The entries ``EnabledWhen`` shows ``context``, then each
        visibility check passes, in order (Effect's ``filterList``)."""
        enabled = [(key, e) for key, e in entries.items() if _visible(e.annotations, context)]

        @gen
        def run():
            shown: list[D] = []
            for key, entry in enabled:
                if (yield from self._invokes[kind, key].visible(method, key)):
                    shown.append(descriptor(entry))
            return shown

        return run

    def list_tools(
        self, context: RequestContext
    ) -> Effect[list[Tool], RequestRejected, McpRequestContext]:
        """The tools a ``tools/list`` request from ``context`` sees: those
        ``EnabledWhen`` enables for its client and no visibility middleware
        hides, in order, then each tool source's that its visibility shows,
        listed by the first source owning its name and when no tool is
        registered under it. Fails with ``RequestRejected`` when middleware
        or a source rejects the list."""
        registered = self._listed("tools/list", "tool", self._tools, lambda e: e.tool, context)
        if not self._sources:
            return registered
        # Tools registered now, hidden ones included, take precedence over the
        # sources, whatever the sources register while they list.
        seen = set(self._tools)
        sources = tuple(self._sources)

        def owned(found: Sequence[list[Tool]]) -> list[Tool]:
            listed = list(found[0])
            for source, tools in zip(sources, found[1:], strict=True):
                for tool in tools:
                    name = tool["name"]
                    if name not in seen and self._source_for(name) is source:
                        seen.add(name)
                        listed.append(tool)
            return listed

        lists = [registered, *(self._source_list(source) for source in sources)]
        return all_effects(lists, concurrency="unbounded").map(owned)

    def _source_list(
        self, source: _Source
    ) -> Effect[list[Tool], RequestRejected, McpRequestContext]:
        """The tools ``source`` lists that its visibility shows."""
        invoke = source.invoke

        @gen
        def run():
            tools = yield from invoke.list_tools(source.entry.list)
            shown: list[Tool] = []
            for tool in tools:
                visible = yield from invoke.visible("tools/list", tool["name"])
                if visible:
                    shown.append(_with_annotation_title(tool))
            return shown

        return run

    def _source_for(self, name: str) -> _Source | None:
        return next((source for source in self._sources if source.owns(name)), None)

    def list_resources(
        self, context: RequestContext
    ) -> Effect[list[Resource], RequestRejected, McpRequestContext]:
        """The resources a ``resources/list`` request from ``context`` sees,
        filtered and failing as in ``list_tools``."""
        return self._listed(
            "resources/list", "resource", self._resources, lambda e: e.resource, context
        )

    def list_resource_templates(
        self, context: RequestContext
    ) -> Effect[list[ResourceTemplate], RequestRejected, McpRequestContext]:
        """The resource templates a ``resources/templates/list`` request from
        ``context`` sees, filtered and failing as in ``list_tools``."""
        return self._listed(
            "resources/templates/list", "template", self._templates, lambda e: e.template, context
        )

    def list_prompts(
        self, context: RequestContext
    ) -> Effect[list[Prompt], RequestRejected, McpRequestContext]:
        """The prompts a ``prompts/list`` request from ``context`` sees,
        filtered and failing as in ``list_tools``."""
        return self._listed("prompts/list", "prompt", self._prompts, lambda e: e.prompt, context)

    def find_tool(self, name: str, context: RequestContext) -> ToolEntry | None:
        """The tool called ``name`` when ``EnabledWhen`` enables it for
        ``context`` 's client, else ``None`` (visibility middleware is not
        consulted)."""
        entry = self._tools.get(name)
        return entry if entry is not None and _visible(entry.annotations, context) else None

    def routes_tool(self, name: str, context: RequestContext) -> bool:
        """Whether a call of ``name`` reaches a handler: an enabled tool, or
        a tool source when no tool is registered under it (visibility
        middleware is not consulted)."""
        if name in self._tools:
            return self.find_tool(name, context) is not None
        return self._source_for(name) is not None

    def call_tool_for(
        self,
        params: CallToolParams,
        context: RequestContext,
        *,
        before_handle: Callable[[Tool], Effect[None, McpError]] = lambda _: _VOID,
    ) -> Effect[
        CallToolResult | InputRequired,
        McpError | RequestRejected,
        RequestServices,
    ]:
        """The outcome of ``params`` 's call; an unknown tool is invalid
        params, a hidden one rejected as unknown. ``before_handle`` runs once
        the request's visibility accepted the tool, before its handler; a
        sourced tool has no input schema, so it skips it."""
        return suspend(lambda: self._call_tool_for(params, context, before_handle))

    def _call_tool_for(
        self,
        params: CallToolParams,
        context: RequestContext,
        before_handle: Callable[[Tool], Effect[None, McpError]],
    ) -> Effect[CallToolResult | InputRequired, McpError | RequestRejected, RequestServices]:
        name = params["name"]
        hidden = RequestRejected(InvalidParams(f"Tool '{name}' not found"))
        if name not in self._tools:
            source = self._source_for(name)
            if source is None:
                return fail(InvalidParams(f"Tool '{name}' not found"))
            arguments: JsonObject = params.get("arguments") or {}
            handler = suspend(lambda: source.entry.call(name, arguments)).pipe(
                catch_tag(NoSuchElementException, lambda _: HIDDEN)
            )
            return source.invoke(
                handler, method="tools/call", target=name, payload=params, hidden=hidden
            )
        entry = self.find_tool(name, context)
        if entry is None:
            return fail(InvalidParams(f"Tool '{name}' not found"))
        return self._invokes["tool", name](
            suspend(lambda: before_handle(entry.tool)).and_then(
                suspend(lambda: entry.handle(params.get("arguments")))
            ),
            method="tools/call",
            target=name,
            payload=params,
            hidden=hidden,
        )

    def read_resource_for(
        self, uri: str, context: RequestContext
    ) -> Effect[ReadResourceResult, McpError | RequestRejected | ResourceNotFound, RequestServices]:
        """The read of ``uri``: ``ResourceNotFound`` when nothing serves it,
        or a visibility hides what does (a hidden resource does not fall
        through to a template)."""
        entry = self._resources.get(uri)
        if entry is not None and _visible(entry.annotations, context):
            return self._invokes["resource", uri](
                entry.handle,
                method="resources/read",
                target=uri,
                payload={"uri": uri},
                hidden=ResourceNotFound(uri),
            )
        for key, template in self._templates.items():
            params = template.match(uri)
            if params is not None and _visible(template.annotations, context):
                return self._invokes["template", key](
                    suspend(lambda template=template, params=params: template.handle(uri, params)),
                    method="resources/read",
                    target=uri,
                    payload={"uri": uri},
                    hidden=ResourceNotFound(uri),
                )
        return fail(ResourceNotFound(uri))

    def get_prompt_for(
        self, name: str, arguments: Mapping[str, str], context: RequestContext
    ) -> Effect[GetPromptResult | InputRequired, McpError | RequestRejected, RequestServices]:
        """The prompt ``name`` filled with ``arguments`` for ``context``, or
        an ``InputRequired`` asking the client for more. An unknown, disabled
        or hidden prompt fails with ``InvalidParams``; a handler fails with
        its ``McpError``, rejecting middleware with ``RequestRejected``."""
        entry = self._prompts.get(name)
        not_found = InvalidParams(f"Prompt '{name}' not found")
        if entry is None or not _visible(entry.annotations, context):
            return fail(not_found)
        return self._invokes["prompt", name](
            suspend(lambda: entry.handle(arguments)),
            method="prompts/get",
            target=name,
            payload={"name": name, "arguments": dict(arguments)},
            hidden=not_found,
        )

    def skills_for(
        self, method: str, params: JsonObject, context: RequestContext
    ) -> Effect[JsonObject, McpError, McpRequestContext]:
        """Answer one of the Skills extension's methods."""
        return unwrap_rejected(
            skills.serve(
                self.skills, method, params, lambda annotations: _visible(annotations, context)
            )
        )

    def complete_for(
        self, params: CompleteParams
    ) -> Effect[CompleteResult, InvalidParams | InternalError | RequestRejected, RequestServices]:
        """The completions of ``params`` 's prompt or template argument, at
        most 100 (``hasMore`` set when cut). An unknown reference or
        argument, or a hidden one, fails with ``InvalidParams``; a failing
        handler with its ``InternalError``, rejecting middleware with
        ``RequestRejected``."""
        ref = params["ref"]
        argument = params["argument"]
        key = (
            f"prompt/{ref['name']}/{argument['name']}"
            if ref["type"] == "ref/prompt"
            else f"resource/{ref['uri']}/{argument['name']}"
        )
        unknown = InvalidParams("Unknown completion reference or argument")
        found = self._completions.get(key)
        if found is None:
            return fail(unknown)
        context = params.get("context") or {}
        completed = found.invoke(
            suspend(lambda: found.handler(argument["value"], context)),
            method="completion/complete",
            target=found.target,
            payload=params,
            hidden=unknown,
        )
        return completed.map(_at_most_100)

    # --- the direct service (Effect's ``callTool``, ``findResource``, ...) --------------

    def call_tool(
        self, params: CallToolParams
    ) -> Effect[CallToolResult, McpError, McpServerClient]:
        """Call a tool for the current session. Middleware rejecting it
        fails with its MCP error."""
        return _with_request(
            lambda context: unwrap_rejected(self.call_tool_for(params, context))
        ).flat_map(_complete)

    def find_resource(self, uri: str) -> Effect[ReadResourceResult, McpError, McpServerClient]:
        """Read a resource for the current session."""

        def not_found(error: ResourceNotFound) -> Effect[Never, InvalidParams]:
            return fail(InvalidParams(f"Resource '{error.uri}' not found"))

        def read(context: RequestContext) -> Effect[ReadResourceResult, McpError, RequestServices]:
            found = self.read_resource_for(uri, context).pipe(
                catch_tag(ResourceNotFound, not_found)
            )
            return unwrap_rejected(found)

        return _with_request(read)

    def get_prompt_result(
        self, name: str, arguments: Mapping[str, str] | None = None
    ) -> Effect[GetPromptResult, McpError, McpServerClient]:
        """Get a prompt for the current session."""
        return _with_request(
            lambda context: unwrap_rejected(self.get_prompt_for(name, arguments or {}, context))
        ).flat_map(_complete)

    def completion(
        self, params: CompleteParams
    ) -> Effect[CompleteResult, McpError, McpServerClient]:
        """Complete an argument for the current session."""
        return _with_request(lambda _: unwrap_rejected(self.complete_for(params)))

    # --- notifications -----------------------------------------------------------------

    def connect(self, peer: Peer) -> None:
        """Register a transport's connected client, so notifications reach
        it (replacing one with its ``client_id``)."""
        self._peers[peer.client_id] = peer

    def next_client_id(self) -> int:
        """A new client id: 1, 2, 3, ... for this server."""
        return next(self._ids)

    def disconnect(self, client_id: int) -> None:
        """Stop sending notifications to client ``client_id`` (a no-op when
        it is not connected)."""
        self._peers.pop(client_id, None)

    @property
    def list_change_revision(self) -> int:
        """The newest list change's; a new listener ignores it and older ones."""
        return self._revision.value

    @property
    def subscribe_events(self) -> Effect[Subscription[Event], Never, Scope]:
        """A listener's feed of what subscriptions carry, for its scope."""
        return self._events.subscribe()

    def notify(self, method: NotificationMethod, params: JsonObject | None = None) -> Effect[None]:
        """Send a notification. A log message or progress sent while serving
        a request goes to that request's client. List changes of a kind made
        in one scheduling window go out once, after it. The others go to
        every connected client that wants them and every subscription that
        asked; a client too slow to take them gets those that say the same of
        a list or resource once. A request waits for its own client's copy,
        so that it precedes the response."""
        body: JsonObject = {} if params is None else params

        @gen
        def run():
            current = yield from service_option(RequestOutbound)
            if method in _REQUEST_NOTIFICATIONS and current is not None:
                yield from current.value(method, body)
                return None
            request = yield from service_option(McpRequestContext)
            origin = None if request is None else request.value.client_id
            if method in _LIST_CHANGES:
                # Whole once begun: later changes join it, so it must go out.
                changed = suspend(lambda: self._list_changed(method, body, origin))
                delivered = yield from changed.uninterruptible()
            else:
                notification = _Notification(method, body)
                delivered = notification.delivery_to(origin)
                yield from self._publish(notification)
            return (yield from delivered)

        return run

    def _list_changed(
        self, method: str, body: JsonObject, origin: int | None
    ) -> Effect[Effect[None]]:
        """Queue a list change, giving its delivery to ``origin``."""
        self._revision.value += 1
        change = self._pending_changes.get(method)
        queued: Effect[object] = _VOID
        if change is None:
            # Queued even with no client yet: one that initializes before it goes
            # out has a newer revision, so it drops it.
            change = self._pending_changes[method] = _Notification(method, body)
            queued = self._flush(change).fork_daemon()
        change.revision = self._revision.value
        return queued.as_(change.delivery_to(origin))

    def _flush(self, change: _Notification) -> Effect[None]:
        def run() -> Effect[None]:
            del self._pending_changes[change.method]
            return self._publish(change)

        return suspend(run)

    def _publish(self, notification: _Notification) -> Effect[None]:
        """Send it to every client that wants it. Each origin is released once
        its client has its copy, or gets none."""
        method, body = notification.method, notification.body
        revision, origins = notification.revision, notification.origins

        @gen
        def run():
            if method in SUBSCRIPTION_EVENTS:
                yield from self._events.publish(Event(method, body, revision))
            for peer in list(self._peers.values()):
                delivery = peer.deliver(method, body, revision)
                delivered = origins.pop(peer.client_id, None)
                if delivered is not None:
                    taken = delivery.and_then(peer.settled)
                    delivery = taken.ensuring(delivered.succeed(None))
                # On its own fiber, so one client that stopped reading holds up no other.
                yield from delivery.fork_daemon(start_immediately=True)

        @gen
        def release():
            for delivered in origins.values():
                yield from delivered.succeed(None)

        return run.ensuring(release)

    def notify_elicitation_complete(self, client_id: int, elicitation_id: str) -> Effect[None]:
        """Tell one client that its URL elicitation finished (a no-op when
        the client is gone)."""
        peer = self._peers.get(client_id)
        if peer is None:
            return _VOID
        complete: JsonObject = {"elicitationId": elicitation_id}
        return peer.deliver("notifications/elicitation/complete", complete).and_then(peer.settled)


class McpServer(Tag[McpServerService], key="effect/ai/McpServer"):
    """The MCP server whose tools, resources and prompts the transports
    serve."""


def _complete[A](outcome: A | InputRequired) -> Effect[A, InvalidParams]:
    """The direct service has no client to return an ``InputRequired`` to."""
    if isinstance(outcome, InputRequired):
        return fail(InvalidParams(_NO_CLIENT_INPUT))
    return succeed(outcome)


def _at_most_100(result: CompleteResult) -> CompleteResult:
    completion = result["completion"]
    values = completion["values"]
    if len(values) <= 100:
        return result
    return {
        **result,
        "completion": {**completion, "values": values[:100], "hasMore": True},
    }
