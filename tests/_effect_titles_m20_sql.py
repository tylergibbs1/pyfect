"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
SQL clients and the key-value store.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/sql/SqlClient.test.ts": (
        "merges transaction context when begin replaces the fiber context",
        "provides transaction context and restores caller context on success and failure",
    ),
    "effect/test/sql/Statement.test.ts": (
        "overrides statement span names with SpanNameGenerator while keeping attributes",
    ),
    "platform/node/test/KeyValueStore.test.ts": ("string values keep a leading U+FEFF",),
    "sql/d1/test/Client.test.ts": (
        "fails with SqlError when prepare throws on raw and unprepared queries",
        "names batches with the configured target and SpanNameGenerator",
    ),
    "sql/mssql/test/Client.test.ts": ("passes requestTimeout to Tedious",),
    "sql/pg/test/Client.integration.test.ts": (
        "queryTextValues uses the active transaction and preserves column names",
        "reads and binds built-in ranges and multiranges",
    ),
    "sql/pg/test/PgPool.in-process.test.ts": (
        "closes a pool.use callback's scope with the callback on a TTL pool",
        "does not strand an expired lease when a TTL checkout is interrupted at the expiry check ($name)",  # noqa: E501
        "keeps physical pool capacity occupied until a retired transport closes ($name)",
        "overrides queryTextValues span names with SpanNameGenerator while keeping attributes",
        "retires a session left in a pin-owned transaction without retiring closed or caller-owned ones",  # noqa: E501
    ),
    "sql/sqlite-node/test/SqliteMigrator.test.ts": ("runs migration id 0 on a fresh database",),
}
