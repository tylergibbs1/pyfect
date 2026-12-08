"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
SQL clients and the key-value store.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "sql/pg/test/PgPool.in-process.test.ts": (
        "closes a pool.use callback's scope with the callback on a TTL pool",
        "does not strand an expired lease when a TTL checkout is interrupted at the expiry check ($name)",  # noqa: E501
        "keeps physical pool capacity occupied until a retired transport closes ($name)",
        "retires a session left in a pin-owned transaction without retiring closed or caller-owned ones",  # noqa: E501
    ),
}
