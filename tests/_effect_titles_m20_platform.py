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
}
