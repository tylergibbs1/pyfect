"""Effect 4.1.7 test titles whose behaviour waits for pyfect 0.8.0 (docs/VERSIONING.md), by the
Effect change they came with. They are open (NOT_PORTED), never permanent omissions; the branch
that makes a change deletes its titles.

pyfect keeps its own tests of the 0.7.x behaviour until then.
"""

from __future__ import annotations

TITLES: dict[int, dict[str, tuple[str, ...]]] = {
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
    10972: {
        "effect/test/cluster/ClusterCron.test.ts": (
            "runs a failed instant once and moves on to the next (calculateNextRunFromPrevious: %s)",  # noqa: E501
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
}
