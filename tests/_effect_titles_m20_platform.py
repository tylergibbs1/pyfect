"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
file system, processes, stdio, workers and observability, with the titles of Effect
#10983 that may be portable (fibers, the scheduler and hex), which are triaged with them.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/Fiber.test.ts": (
        "holds the reference defaults when the context provides none",
        "holds the runFork scheduler option after a fiber ran on the same context",
        "preserves context maxDepth under runForkWith with a scheduler override",
        "refreshes when a cached service is added by key",
    ),
    "effect/test/Scheduler.test.ts": (
        "runFork runs on the default scheduler of the Scheduler reference",
    ),
    "effect/test/encoding/Hex.test.ts": ("accepts exactly the hexadecimal digits in either case",),
    "effect/test/observability/OtlpConfig.test.ts": (
        "applies OTEL queue size limits and onDrop from environment config",
    ),
    "effect/test/observability/OtlpExporter.test.ts": (
        "allows unbounded concurrency when explicitly configured",
        "bounds pending queue separately from in-flight batches and caps concurrency including retries",  # noqa: E501
        "drains in-flight and pre-flush items across out-of-order completion without cancelling",
        "drains pushed items and still exports empty snapshots when exportEmpty is enabled",
        "exports remaining telemetry concurrently and waits for all requests on parallel scope shutdown",  # noqa: E501
        "returns from scope close at shutdownTimeout even with an uninterruptible client",
        "serializes overlapping timer and threshold exports when concurrency is 1",
        "waits for a healthy in-flight sibling on flush and shutdown \x00 cooldown",
    ),
    "effect/test/observability/OtlpMetrics.test.ts": (
        "serializes overlapping flushes and sends a fresh delta snapshot",
    ),
    "opentelemetry/test/OtelMetrics.test.ts": (
        "keeps counter deltas across a failed collection",
        "keeps series of one metric apart by their attributes across collections",
    ),
    "platform/node-shared/test/NodeChildProcessSpawner.test.ts": (
        "does not signal or poll the process group when terminating a running child",
    ),
    "platform/node-shared/test/NodeFileSystem.test.ts": (
        "writeAll does not rewrite bytes when a later chunk fails with ESPIPE",
    ),
    "platform/node-shared/test/NodeStdio.test.ts": (
        "exits when stdin consumers stop while the pipe stays open and supports later reads",
    ),
    "platform/node/test/NodeWorkerRunner.test.ts": (
        "terminates an unresponsive worker at CloseTimeout",
    ),
}
