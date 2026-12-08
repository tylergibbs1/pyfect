"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
the core runtime, data types, cluster, workflow, event log and reactivity.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/BigDecimal.test.ts": (
        "normalize caches results without changing the original's enumerable properties",
        "normalize returns the same cached result through a proxy",
    ),
    "effect/test/Cache.test.ts": (
        "%s publishes its lookup before starting it",
        "a waiter reading again after a zero-TTL lookup starts a new lookup",
        "a waiter leaving during lookup startup does not interrupt the first caller",
        "throwing lookup and timeToLive callbacks do not leave entries behind",
        "refresh publishes its value after forked children shut down",
        "refresh over a cached value keeps it readable and does not lose invalidations during lookup startup",  # noqa: E501
    ),
    "effect/test/Context.test.ts": (
        "exposes the key of a missing service on the thrown defect",
        "merges a small context without copying the left-hand map",
        "reuses the overlay slot when an overlaid key is added again",
    ),
    "effect/test/Effect.test.ts": (
        "failure keeps the stack frame of the innermost traced call",
        "provideService call forms",
        "sequential reads arrays like the array iterator",
        "sequential looks up the iterator once",
        "record reads every field when each execution starts",
        "record defines inherited keys as own properties",
        "callback cleanup that suspends and then dies is awaited and added to the interruption",
        "deeply nested generators complete, with and without an asynchronous innermost step",
        "onExit keeps the original exit unless its finalizer fails, whether the finalizer suspends or returns an exit",  # noqa: E501
        "passes handlers only the cause or error, however many parameters they declare",
        "should skip the call-site stack when captureStackTrace is false",
        "resumes a fiber whose captured async context can no longer be entered",
    ),
    "effect/test/Fiber.test.ts": (
        "follows nested spans and stack frames, then restores the outer cache",
        "reads every cached service when one changes together with a span",
    ),
    "effect/test/HashMap.test.ts": (
        "set and remove leave earlier maps unchanged while trie nodes grow and shrink",
        "finalized nested snapshots ignore later writes to the source batch",
    ),
    "effect/test/Latch.test.ts": ("isLatch accepts a Latch and rejects a Semaphore",),
    "effect/test/Layer.test.ts": (
        "forked memo maps build fresh layers again but reuse other parent layers",
    ),
    "effect/test/PartitionedSemaphore.test.ts": (
        "isPartitionedSemaphore accepts a PartitionedSemaphore and rejects a Semaphore",
    ),
    "effect/test/Pool.test.ts": (
        "an item's release returns its lease when its effect runs, not when it is built",
        "stops acquiring once the last waiting borrower has its failure",
        "counts an acquisition that outlives its interrupted borrower",
        "stops counting a pre-warming acquisition when the pool scope closes",
    ),
    "effect/test/PubSub.test.ts": ("isSubscription accepts a Subscription and rejects its PubSub",),
    "effect/test/Queue.test.ts": (
        "one take effect takes a message each time it runs, waiting while the queue is empty",
        "an offer to a bounded queue waits only while the queue is open and full",
    ),
    "effect/test/Schedule.test.ts": (
        "min - keeps a completed %s child inactive for the current run",
    ),
    "effect/test/Semaphore.test.ts": (
        "isSemaphore accepts a Semaphore and rejects a PartitionedSemaphore",
        "traces only the queued wait, leaving the body in the caller span",
        "ends an interrupted wait without leaking permits",
    ),
    "effect/test/Stream.test.ts": ("throttleEnforce - ignores wall clock rollback",),
    "effect/test/Supervisor.test.ts": (
        "a fork reports the forker as parent before the forker continues, and a root fiber has none",  # noqa: E501
        "a wait that completes at once, or a yield, does not block",
        "a blocked fiber unblocks when its wait completes or it is interrupted",
        "a fiber keeps its first Supervisor when its context changes, and its forks take the new one",  # noqa: E501
        "a Deferred wait reports the Deferred",
        "a race reports the Set of fibers it forked",
        "a transaction that retries reports the TxRefs it read",
        "Effect.callback reports its blockedOn option, or undefined without one",
        "combine calls each Supervisor once, outer first, even when the combinations overlap",
        "Supervisor.layer adds to the Supervisor in place, unless it is already there",
        "Effect.withSupervisor observes its own child fiber and what it forks, and returns the result",  # noqa: E501
    ),
    "effect/test/TestClock.test.ts": (
        "stateUnsafe lists the pending sleeps soonest first, with the Latch each sleeper blocks on",
        "a test's Supervisor never sees the warning timer",
    ),
    "effect/test/Tracer.test.ts": (
        "ends its span under the caller's tracer context and restores the caller's frame",
    ),
    "effect/test/TxRef.test.ts": ("isTxRef accepts a TxRef and rejects a Ref",),
    "effect/test/cluster/ClusterWorkflowEngine.test.ts": (
        "wakes a polling parent only after a discarded child's result is saved",
    ),
    "effect/test/cluster/Entity.test.ts": (
        "runs mailbox work under the request server span via replier.withParentSpan",
        "leaves the effect unchanged when request tracing is disabled",
    ),
    "effect/test/cluster/ResourceMap.test.ts": (
        "a value visible to getUnsafe survives its only get being interrupted",
    ),
    "effect/test/cluster/Sharding.test.ts": (
        "qualifies client and server RPC spans with the entity type",
        "completes a request sent as the idle reaper wakes at every interleaving",
        "does not schedule reaper sleeps while idle and resumes eviction when an entity activates",
    ),
    "effect/test/eventlog/EventLog.test.ts": (
        "replay rebuilds a fresh projection from a persisted journal in id order, through compactors, before the layer is ready",  # noqa: E501
        "invalidates entries another tab commits once, without running their handlers",
    ),
    "effect/test/reactivity/Hydration.test.ts": (
        "withServerValue can check registry.has without evaluating missing atoms",
        "has follows wrapped serializable atoms",
    ),
    "effect/test/workflow/WorkflowEngine.test.ts": (
        "layerMemory retries an activity on a durable schedule across suspensions",
        "layerMemory durable retry replays the schedule's random draws",
        "layerMemory durable retry propagates mixed causes like Effect.retry",
    ),
}
