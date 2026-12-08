"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
XML and workflows.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    # #10913's retention tests: the empty scope part of each is open.
    "effect/test/cluster/ClusterWorkflowEngine.test.ts": (
        "releases empty scopes, superseded instances, and wait sets across suspended replays",
    ),
    "effect/test/encoding/Xml.test.ts": (
        "keeps the namespaces of strictly decoded trees",
        "matches namespaces in Clark notation",
    ),
    "effect/test/workflow/Workflow.test.ts": (
        "propagates finalizer interruption without producing a Complete result",
    ),
    "effect/test/workflow/WorkflowEngine.test.ts": (
        "layerMemory releases empty scopes, superseded instances, and wait sets across suspended replays",  # noqa: E501
    ),
}
