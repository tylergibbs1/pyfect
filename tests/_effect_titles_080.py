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
    10149: {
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
    10868: {
        "effect/test/cluster/ClusterWorkflowEngine.test.ts": (
            "fails an awaited self-execution with a stored defect while allowing discarded self-execution",  # noqa: E501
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
    10982: {
        "effect/test/ai/McpServer/McpServer.test.ts": (
            "invalid custom JSON Schema fragment or title annotation",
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
    # On 2026-07-28, McpTest's call_tool and get_prompt fail with an InputRequired instead of
    # returning the input_required result, which widens their error type.
    11561: {
        "effect/test/ai/McpServer/McpTest.test.ts": (
            "pauses and resumes a 2026-07-28 tool call that requires input",
            "pauses and resumes a 2026-07-28 prompt that requires input",
        ),
    },
}
