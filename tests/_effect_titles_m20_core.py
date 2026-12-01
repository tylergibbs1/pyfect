"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
effects, streams, loggers, tracers, XML and workflows.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/Effect.test.ts": (
        "empty handlers with a failing orElse behave like unwrapReason",
    ),
    "effect/test/Logger.test.ts": (
        "runs Logger.make synchronously in the logging fiber and defects on throw",
    ),
    "effect/test/Stream.test.ts": (
        "runDrain closes its scope before completing on early termination",
        "toPull finalizes a stream stopped by take no later than scope close",
        "toPull runs ensuring before Done and leaves callback finalizers until scope close",
        "toQueue finalizes the stream before the surrounding scope closes",
    ),
    "effect/test/Tracer.test.ts": (
        "treats an external span as parent context rather than a recording target",
    ),
    "effect/test/encoding/Xml.test.ts": (
        "keeps the namespaces of strictly decoded trees",
        "matches namespaces in Clark notation",
    ),
    "effect/test/workflow/Workflow.test.ts": (
        "propagates finalizer interruption without producing a Complete result",
    ),
}
