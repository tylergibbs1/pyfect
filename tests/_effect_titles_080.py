"""Effect 4.1.7 test titles whose behaviour waits for pyfect 0.8.0 (docs/VERSIONING.md), by the
Effect change they came with. They are open (NOT_PORTED), never permanent omissions; the branch
that makes a change deletes its titles.

pyfect keeps its own tests of the 0.7.x behaviour until then.
"""

from __future__ import annotations

TITLES: dict[int, dict[str, tuple[str, ...]]] = {
    # Effect 4.2.0's YAML parser rejects text pyfect's 0.7.x `parse` and `parse_all` read
    # (content after a quoted key, flow indicators in plain flow scalars, a plain scalar
    # continuing after a comment, tabs after a dash, tags, directives other than `%YAML 1.2`,
    # merges past 100,000 copied keys, nesting past 1000) and resolves plain scalars
    # case-sensitively (`tRuE` is a string), so a document that parses today could fail or change.
    # It also reads a quote after a `:` inside a plain flow scalar as text and lets a comment
    # sit between a flow key and its `:`, where 0.7.x reads `{a:'b'}` as a JSON-like pair and
    # continues a plain flow scalar after a comment.
    #
    # Cookies are keyed by name alone today (a Mapping), so a later same-name cookie for
    # another domain or path replaces the first. Effect keys them by name, domain and path and
    # makes ``Cookies.cookies`` an ordered array. Effect also builds each ``toHttpEffect`` app
    # and ``serve`` with a fresh router, where today a sub-app's routes land on the outer one.
    #
    # OtlpTracer.layerFromConfig reads OTEL_TRACES_SAMPLER and OTEL_TRACES_SAMPLER_ARG: a deployment
    # that sets them for other SDKs starts dropping spans, and an unsupported value fails the layer.
    #
    # FileSystem.glob reads a string pattern as a PathFilter input (Effect-TS/effect@a366aea):
    # a `..` segment, a UNC path or an escaped separator dies, absolute patterns, `exclude` and
    # `dot` go away and the root is never a result. pyfect 0.7 keeps its string patterns, so
    # those programs still run; PathFilter and pattern-list inputs follow Effect 4.2 already.
    10149: {
        "effect/test/FileSystem.test-utils.ts": (
            "glob dies on a UNC path, a .. segment or an escaped separator",
            "glob follows a named symlink but not through **",
        ),
        "effect/test/observability/OtlpTracer.test.ts": (
            "follows OTEL_TRACES_SAMPLER and OTEL_TRACES_SAMPLER_ARG",
            "fails on an unsupported OTEL_TRACES_SAMPLER or OTEL_TRACES_SAMPLER_ARG",
        ),
        "effect/test/encoding/Yaml.test.ts": (
            "rejects block keys with content after their closing quote",
            "rejects a plain scalar continuing after a comment on a document start line",
            "rejects %s with parse and parseAll",
            "reads %s with parse and parseAll",
            "resolves plain scalars with the core schema",
            "rejects a sequence on the %s",
            "rejects a document whose merges copy more than 100,000 keys",
            "rejects content that does not match %s in %j",
            "counts a sequence item's mapping before its first value",
            "rejects deeper %s nesting",
        ),
        "effect/test/http/Cookies.test.ts": (
            "keeps same-name cookies with a different domain or path, in the order they were last set",  # noqa: E501
            "set, expireCookie and merge replace only the cookie with the same domain and path",
            "serializerIso round trips an ordered array of scoped cookies",
            "deletes every scope of a cookie cleared in one response",
            "toCodecJson",
        ),
        "effect/test/http/HttpClient.test.ts": (
            "withCookiesRef stores same-name cookies set for different paths in one response",
        ),
        "effect/test/http/HttpRouter.test.ts": (
            "mounts a sub-app at one of its own routes",
            "serve does not reuse an HttpRouter.layer memoized outside it",
        ),
    },
    10818: {
        "effect/test/workflow/Workflow.test.ts": (
            "captures compensation defects in Complete results by default",
            "lets compensation defects escape when CaptureDefects is disabled",
        ),
        "effect/test/workflow/WorkflowEngine.test.ts": (
            "layerMemory resumes a waiting parent when a child's compensation defects",
        ),
    },
    10820: {
        "effect/test/rpc/RpcClient.test.ts": (
            "links a batched HTTP request to every caller RPC span in a root batch span",
        ),
    },
    10835: {
        "effect/test/reactivity/Atom.test.ts": (
            "stream rerun without items produces NoSuchElementError",
        ),
    },
    # Today a running non-detached child that leads its own group can have that whole group
    # signalled. Effect signals only the child, so its children could keep running.
    10846: {
        "platform/node-shared/test/NodeChildProcessSpawner.test.ts": (
            "does not signal or poll the process group when terminating a running child",
        ),
    },
    10868: {
        "effect/test/cluster/ClusterWorkflowEngine.test.ts": (
            "fails an awaited self-execution with a stored defect while allowing discarded self-execution",  # noqa: E501
        ),
    },
    10887: {
        "effect/test/observability/OtlpExporter.test.ts": (
            "normalizes fractional maxBatchSize and NaN limits without wedging or unbounding",
        ),
    },
    10909: {
        "effect/test/cluster/ClusterWorkflowEngine.test.ts": (
            "parks an exhausted Activity.retry under SuspendOnFailure and replays stored failures on resume",  # noqa: E501
            "retries a failing activity under SuspendOnFailure",
        ),
        "effect/test/workflow/WorkflowEngine.test.ts": (
            "layerMemory isolates RetryingExecution when a child started inside Activity.retry wakes its parent",  # noqa: E501
            "layerMemory parks an exhausted Activity.retry under SuspendOnFailure and replays stored failures on resume",  # noqa: E501
            "layerMemory retries a failing activity under SuspendOnFailure",
        ),
    },
    10922: {
        "effect/test/jose/Jws.test.ts": (
            "maps crypto backend failures without exposing diagnostics",
        ),
    },
    # An unref'ed child that exits non-zero, or whose scope closes, has its whole process group
    # signalled today. Effect leaves the group alone, so the child's descendants keep running.
    10931: {
        "effect/test/process/ChildProcessSpawnerTest.ts": (
            "should not cleanup descendants after an unrefed parent exits non-zero",
        ),
    },
    10939: {
        "effect/test/Config.test.ts": (
            "keeps ConfigError message readable after cause replacement",
        ),
    },
    10942: {
        "effect/test/ai/McpServer/McpServer.test.ts": (
            "reports handler InvalidParams as -32602 on 2025-06-18 while preserving return mode",
            "reports handler InvalidParams as an isError tool result on 2025-11-25",
        ),
    },
    # Widening ``mcp_client.ClientProtocolVersion`` also widens the client's output types
    # (``McpClientService.protocol_version``, ``TransportService.protocol``).
    10943: {
        "effect/test/ai/McpClient.test.ts": (
            "should connect and call tools on 2025-03-26 and 2025-06-18",
        ),
    },
    10972: {
        "effect/test/cluster/ClusterCron.test.ts": (
            "runs a failed instant once and moves on to the next (calculateNextRunFromPrevious: %s)",  # noqa: E501
        ),
    },
    10976: {
        "effect/test/http/HttpEffect.test.ts": (
            "reports a failed cause without the built-in client errors",
        ),
    },
    10982: {
        "effect/test/ai/McpServer/McpServer.test.ts": (
            "invalid custom JSON Schema fragment or title annotation",
        ),
    },
    10987: {
        "opentelemetry/test/OtelMetrics.test.ts": (
            "keeps series of one metric apart by their attributes across collections",
        ),
    },
    # A non-empty directory that remove refuses is tagged DirectoryNotEmpty (BadResource today), and
    # ENOTEMPTY from other calls too (Unknown today); SystemErrorTag gains a member, so an
    # exhaustive match on it stops type checking.
    11075: {
        "effect/test/FileSystem.test-utils.ts": (
            "remove deletes empty directories, requires recursive for non-empty ones and force for missing paths",  # noqa: E501
        ),
    },
    # An endpoint whose explicit closed ``params`` schema lacks a segment-leading path
    # parameter is accepted today (the parameter is ignored); Effect throws when it is defined.
    11114: {
        "effect/test/httpapi/HttpApiEndpoint.test.ts": (
            "rejects undeclared segment-leading parameters on explicit closed params",
            "validates against encoded wire keys in both codec modes",
            "validates prefixed paths across endpoint, group, and api prefixing",
        ),
    },
    # A toolkit tool whose success JSON Schema is a string lists no outputSchema and answers
    # plain text, without the structuredContent a 2026-07-28 client may read today. Effect 4.2.1
    # also rewrote the titles below to read string results that way; pyfect keeps their 0.7.x
    # bodies as guards until then.
    11179: {
        "effect/test/ai/McpServer/LayerHttpRequestScoped.test.ts": (
            "answers an asynchronous tools/call before a scheduler round runs",
        ),
        "effect/test/ai/McpServer/McpConformance/LoggingTest.ts": (
            "should apply every specified log level to the request that declares it",
        ),
        "effect/test/ai/McpServer/McpConformance/ToolsTest.ts": (
            "MUST call a registered tool with valid arguments",
            "SCHEMA returns text content",
            "should list a non-object output schema except for string results",
            "should return primitive structured content except for string results",
        ),
        "effect/test/ai/McpServer/McpServer.test.ts": (
            "registers non-strict tools with identified input schemas",
            "should use the current request when a toolkit was registered by another client",
            "uses toModelOutput parts as tool result content while preserving structuredContent",
        ),
        "effect/test/ai/McpServer/ProtocolAdapters.test.ts": (
            "should isolate interleaved stateful and stateless request contexts",
            "should project ordinary toolkit outputs per revision and preserve mapped content blocks",  # noqa: E501
        ),
    },
    # A failure a "return" mode tool does not declare (an AiError) is answered with the
    # generic message instead of its encoded JSON.
    11256: {
        "effect/test/ai/McpServer/McpServer.test.ts": (
            "returns a generic message for undeclared AiError failures from \u0000",
        ),
    },
    # A PostgreSQL connect is traced today only as the ``db.connect`` child of the statement that
    # waited for it. Effect 4.2 traces every connect attempt as its own ``sql.connect`` span (a
    # root for a pool's background connect, under a password provider's span when it opens
    # one), which changes the spans a traced application exports.
    11266: {
        "sql/pg/test/PgConnection.test.ts": (
            "interrupts a stalled password provider when connectTimeout expires",
        ),
        "sql/pg/test/PgPool.in-process.test.ts": (
            "parents a connection opened by a pooled password provider under the provider's span (pool traced: %s)",  # noqa: E501
            "reports the connect a statement waited for under its span, only with propagation and timing",  # noqa: E501
        ),
    },
    # HttpApiClient spans are named by the method alone today; Effect names them
    # ``GET /users/:id`` and records the template as ``url.template``.
    11273: {
        "effect/test/httpapi/HttpApiClient.test.ts": (
            "records the declared path template only on the endpoint request",
        ),
    },
    # layer_http's max_sessions (default 1000) answers an initialize past the cap with a 503;
    # Effect's maxSessions (default 10_000, or "unbounded") evicts the least recently used
    # idle session instead, whose id then gets a 404.
    11310: {
        "effect/test/ai/McpServer/McpServer.test.ts": (
            "evicts the least recently used idle HTTP session when maxSessions is reached",
            "keeps an HTTP session with an in-flight stream alive past maxSessions until the stream completes",  # noqa: E501
            "validates maxSessions and accepts unbounded",
            "protects a newly initialized HTTP session until its initialize response completes",
            "does not pin a legacy HTTP session from a stateless subscription carrying its session header",  # noqa: E501
        ),
    },
    # Cluster entity RPC spans are renamed from ``Cart.client.get`` / ``Cart.get`` to ``Cart/get``,
    # ``rpc.method`` becomes ``Cart/get``, and ``entity.type`` / ``entity.id`` become
    # ``effect.cluster.entity.type`` / ``effect.cluster.entity.id``: dashboards and alerts that
    # filter on today's names would go blank.
    11375: {
        "effect/test/cluster/Sharding.test.ts": (
            "qualifies client and server RPC spans with the entity type",
        ),
    },
    # Effect leaves out the ``sql.connect`` span of #11266 for a session opened for an untraced
    # checkout; it needs those spans first.
    11401: {
        "sql/pg/test/PgPool.in-process.test.ts": (
            "opens a session without a connection span only for untraced checkouts",
        ),
    },
    # An invalid primary value fails the parse instead of falling back to the alternate or its
    # default, so input a CLI accepted before is rejected.
    11527: {
        "effect/test/cli/Param.test.ts": (
            "orElse and orElseResult keep the primary error when the alternate is absent",
        ),
    },
    # On 2026-07-28, McpTest's call_tool and get_prompt fail with an InputRequired instead of
    # returning the input_required result, which widens their error type.
    11561: {
        "effect/test/ai/McpServer/McpTest.test.ts": (
            "pauses and resumes a 2026-07-28 tool call that requires input",
            "pauses and resumes a 2026-07-28 prompt that requires input",
        ),
    },
}
