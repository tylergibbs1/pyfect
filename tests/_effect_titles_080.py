"""Effect 4.1.7 test titles whose behaviour waits for pyfect 0.8.0 (docs/VERSIONING.md), by the
Effect change they came with. They are open (NOT_PORTED), never permanent omissions; the branch
that makes a change deletes its titles.

pyfect keeps its own tests of the 0.7.x behaviour until then.
"""

from __future__ import annotations

TITLES: dict[int, dict[str, tuple[str, ...]]] = {
    # Effect 4.2.0's YAML parser rejects text pyfect's 0.7.x `parse` reads (content after a
    # quoted key, flow indicators in plain flow scalars, tabs after a dash, tags, merges past
    # 100,000 copied keys, nesting past 1000) and resolves plain scalars case-sensitively
    # (`tRuE` is a string), so a document that parses today could fail or change.
    10149: {
        "effect/test/encoding/Yaml.test.ts": (
            "rejects block keys with content after their closing quote",
            "rejects %s with parse and parseAll",
            "rejects an empty key without a value",
            "resolves plain scalars with the core schema",
            "rejects a tab before a %s",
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
}
