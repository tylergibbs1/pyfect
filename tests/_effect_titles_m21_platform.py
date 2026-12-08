"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
observability, child processes, file system helpers, the CLI, workers and the scheduler.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "platform/node-shared/test/NodeChildProcessSpawner.test.ts": (
        "kill fails with a typed PlatformError for an unsupported signal",
    ),
}
