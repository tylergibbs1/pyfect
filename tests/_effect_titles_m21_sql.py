"""Effect 4.2.1 test titles not ported yet (milestone M21, the move from Effect 4.1.7):
SQL clients.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/sql/SqlClient.test.ts": (
        "runs each statement in order on one connection without executeBatch",
        "prefers executeBatch and transforms each statement's rows",
    ),
    "sql/libsql/test/Client.integration.test.ts": (
        "sends the statements in one libsql batch",
        "keeps nothing from a batch when a later statement fails",
    ),
    "sql/pg/test/Client.integration.test.ts": (
        "binds string and empty arrays using the type inferred by PostgreSQL",
        "batch applies the current statement transformer to each statement",
        "raw reports the affected row count without RETURNING",
        "batch runs on the transaction connection and transforms rows",
        "batch compiles and transforms each statement with its own client",
        "batch propagates its span like a statement",
    ),
    "sql/pg/test/Persistence.integration.test.ts": (
        "starts from a table migrated by an owner connection",
    ),
    "sql/pg/test/PgPool.in-process.test.ts": (
        "connectRetrySchedule retries connect failures until one is not retryable",
        "parents a connection opened by a pooled password provider under the provider's span (pool traced: %s)",  # noqa: E501
        "opens a session without a connection span only for untraced checkouts",
        "rejects queued and follow-up queries on a held checkout after an unconfirmed cancel",
        "preserves a completed query result and blocks an immediate follow-up after connection.interrupt",  # noqa: E501
        "binds cached salted passwords to the credential that produced them",
    ),
    "sql/pg/test/PgPool.integration.test.ts": (
        "retires a held session after an unconfirmed query cancel",
    ),
    "sql/pg/test/SqlEventJournal.integration.test.ts": (
        "a write waits for the journal lock held on another connection",
    ),
    "sql/sqlite-node/test/Client.test.ts": (
        "rejects writes after SQLite rolls back a transaction on conflict",
        "fails a fiber that outlives its transaction and client with a typed error",
    ),
    "sql/sqlite-node/test/PersistedQueue.test.ts": (
        "does not schedule periodic sleeps while idle and resumes lease refreshes when work arrives",  # noqa: E501
    ),
}
