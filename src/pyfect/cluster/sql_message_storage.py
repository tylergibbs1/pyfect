"""Message storage in a SQL database (Effect's ``SqlMessageStorage``).

Envelopes are rows of ``<prefix>_messages`` and replies rows of
``<prefix>_replies``, both keyed by their snowflakes. A request with a
primary key stores it in ``message_id`` (a SHA-256 digest when longer than
the 255-character column), which detects duplicates. ``unprocessed_messages``
claims the rows it returns by setting ``last_read``; a claim lapses after
ten minutes.

On MySQL and SQL Server the key columns (``message_id``, ``shard_id``,
``entity_type``, ``entity_id``) compare exactly, as on SQLite and
PostgreSQL (migration ``0004``, pyfect's): MySQL's in ``utf8mb4_0900_bin``,
SQL Server's in a ``BIN2`` collation, also comparing lengths where a
trailing space can occur (``persistence._sql_keys``); Effect leaves them in
the server's collation, which usually ignores case.
On MySQL, ``delete_processed`` needs MySQL 8.0.1+ or MariaDB 10.6+ for
``SKIP LOCKED``. It runs at READ COMMITTED, which needs ``binlog_format``
``ROW`` or ``MIXED``. Inside a caller's transaction it keeps that
transaction's isolation level, which must also be READ COMMITTED on MySQL
before 8.0.20 and on MariaDB, or it can deadlock with a concurrent reply.

On PostgreSQL, the server ends the storage's transactions once their runner
has not answered for ``ShardingConfig``'s ``shard_lock_expiration``, so a
frozen runner does not keep its row locks. The storage sets
``idle_in_transaction_session_timeout`` for the transactions it begins and
keeps a running ``WithTransaction`` handler's transaction alive. A caller's
own transactions keep their settings.

Python's integers are exact, so ids need no ``SafeIntegers``; SHA-256 comes
from ``hashlib`` (Effect reads a ``Digest`` service).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Generator, Mapping, Sequence
from typing import Any, Final, LiteralString, Never

from pyfect import _json_text
from pyfect import layer as layer_
from pyfect._context_effects import service_option
from pyfect._core import Effect
from pyfect._effect_args import require_effect
from pyfect._js import js_length, text_encode
from pyfect.cause import Cause, Fail
from pyfect.cluster import snowflake as snowflake_
from pyfect.cluster._sql_keys import MSSQL_EXACT_TEXT, key_in
from pyfect.cluster._transaction_idle_timeout import TransactionIdleTimeout
from pyfect.cluster.cluster_error import PersistenceError
from pyfect.cluster.entity_address import EntityAddress
from pyfect.cluster.envelope import Encoded as EnvelopeEncoded
from pyfect.cluster.envelope import PartialRequestEncoded, ShardIdEncoded
from pyfect.cluster.machine_id import MachineId
from pyfect.cluster.message_storage import (
    SAVE_SUCCESS,
    DuplicateEncoded,
    EncodedMessage,
    EncodedStorage,
    MessageStorage,
    MessageStorageService,
    SaveResultEncoded,
    make_encoded,
)
from pyfect.cluster.reply import ChunkEncoded, Encoded, WithExitEncoded
from pyfect.cluster.sharding_config import ShardingConfig, ShardingConfigService
from pyfect.cluster.snowflake import Snowflake
from pyfect.duration import Duration, from_input_unsafe
from pyfect.duration import Input as DurationInput
from pyfect.effect import die, fail, fail_cause, gen, provide_service, succeed, suspend, void
from pyfect.option import Option
from pyfect.persistence._sql_keys import MYSQL_EXACT_TEXT, key_equals, mssql_match
from pyfect.sql import migrator
from pyfect.sql.client import BeginTransaction, SqlClient, SqlClientService, TransactionLevel
from pyfect.sql.connection import Row
from pyfect.sql.error import SqlError, UniqueViolation, UnknownError, is_sql_error
from pyfect.sql.statement import Fragment, Statement

_REQUEST, _ACK_CHUNK, _INTERRUPT = 0, 1, 2
_WITH_EXIT = 0
"""A reply's ``kind``: ``0`` for an exit, ``NULL`` for a chunk."""

_MESSAGE_ID_WIDTH = 255

_MAX_INSERT_ATTEMPTS = 3
"""How many times a save inserts a request whose conflicting row
``delete_processed`` deleted before it could be read."""

_SNOWFLAKE_SPAN = 2**41
"""Snowflake timestamps are signed 42-bit offsets from the epoch."""


def message_id_for_primary_key(primary_key: str) -> str:
    """The stored key: the primary key when it fits the column (in UTF-16
    code units, as Effect measures it), else its
    SHA-256 hex digest (a digest has no ``/``, a composed key always
    does, so the two never collide)."""
    if js_length(primary_key) <= _MESSAGE_ID_WIDTH:
        return primary_key
    return hashlib.sha256(text_encode(primary_key)).hexdigest()


def _shard_id_encoded(text: str) -> ShardIdEncoded:
    group, _, id = text.rpartition(":")
    return {"group": group, "id": int(id)}


def _address(row: Row) -> Any:
    return {
        "shardId": _shard_id_encoded(str(row["shard_id"])),
        "entityType": row["entity_type"],
        "entityId": row["entity_id"],
    }


def _str(value: object) -> str:
    return str(value)


def _reply_from_row(row: Row) -> Encoded:
    if row["kind"] is not None and int(str(row["kind"])) == _WITH_EXIT:
        exit_reply: WithExitEncoded = {
            "_tag": "WithExit",
            "id": _str(row["id"]),
            "requestId": _str(row["request_id"]),
            "exit": _parse(str(row["payload"])),
        }
        return exit_reply
    chunk: ChunkEncoded = {
        "_tag": "Chunk",
        "id": _str(row["id"]),
        "requestId": _str(row["request_id"]),
        "values": _parse(str(row["payload"])),
        "sequence": int(str(row["sequence"])),
    }
    return chunk


def _request_from_row(row: Row) -> PartialRequestEncoded:
    envelope: Any = {
        "_tag": "Request",
        "requestId": _str(row["id"]),
        "address": _address(row),
        "tag": row["tag"],
        "payload": _parse(str(row["payload"])),
        "headers": _parse(str(row["headers"])),
    }
    if row["trace_id"]:
        envelope["traceId"] = row["trace_id"]
        envelope["spanId"] = row["span_id"]
        envelope["sampled"] = bool(row["sampled"])
    return envelope


def _message_from_row(row: Row) -> EncodedMessage:
    kind = int(str(row["kind"]))
    if kind == _REQUEST:
        envelope = _request_from_row(row)
        last: Encoded | None = None
        if row["reply_reply_id"]:
            last = {
                "_tag": "Chunk",
                "id": _str(row["reply_reply_id"]),
                "requestId": _str(row["request_id"]),
                "sequence": int(str(row["reply_sequence"])),
                "values": _parse(str(row["reply_payload"])),
            }
        return EncodedMessage(envelope, last)
    if kind == _ACK_CHUNK:
        ack: Any = {
            "_tag": "AckChunk",
            "id": _str(row["id"]),
            "requestId": _str(row["request_id"]),
            "replyId": _str(row["reply_id"]),
            "address": _address(row),
        }
        return EncodedMessage(ack, None)
    interrupt: Any = {
        "_tag": "Interrupt",
        "id": _str(row["id"]),
        "requestId": _str(row["request_id"]),
        "address": _address(row),
    }
    return EncodedMessage(interrupt, None)


def _group_addresses(
    addresses: Sequence[EntityAddress],
) -> list[tuple[str, str, list[str]]]:
    """``(shard, entity type, entity ids)`` groups, in first-seen order."""
    groups: dict[tuple[str, str], list[str]] = {}
    for address in addresses:
        groups.setdefault((str(address.shard_id), address.entity_type), []).append(
            address.entity_id
        )
    return [(shard, entity_type, ids) for (shard, entity_type), ids in groups.items()]


class _Storage:
    """The ``EncodedStorage`` of one client."""

    def __init__(
        self, sql: SqlClientService, prefix: str, shard_lock_expiration: Duration | None
    ) -> None:
        self.sql = sql
        self.idle_timeout = TransactionIdleTimeout(sql, shard_lock_expiration)
        self.messages = sql.identifier(f"{prefix}_messages")
        self.replies = sql.identifier(f"{prefix}_replies")
        self.supports_booleans: bool = sql.on_dialect_or_else(
            mssql=lambda: False, sqlite=lambda: False, or_else=lambda: True
        )
        self.message_id_enforces_width: bool = sql.on_dialect_or_else(
            mssql=lambda: True, mysql=lambda: True, pg=lambda: True, or_else=lambda: False
        )
        # SQLite ids read as text: drivers that return numbers would round
        self.ids_as_text: bool = sql.dialect == "sqlite"
        self.false = sql.literal("FALSE") if self.supports_booleans else sql.literal("0")
        self.true = sql.literal("TRUE") if self.supports_booleans else sql.literal("1")
        self.kind_request = sql.literal("0")
        self.kind_ack_chunk = sql.literal("1")
        self.kind_interrupt = sql.literal("2")
        self.kind_with_exit = sql.literal("0")
        self.ten_minutes_ago: Fragment = sql.on_dialect_or_else(
            mssql=lambda: sql.literal("DATEADD(MINUTE, -10, GETDATE())"),
            mysql=lambda: sql.literal("NOW() - INTERVAL 10 MINUTE"),
            pg=lambda: sql.literal("NOW() - INTERVAL '10 minutes'"),
            or_else=lambda: sql.literal("DATETIME('now', '-10 minute')"),
        )
        self.now: Fragment = sql.on_dialect_or_else(
            pg=lambda: sql.literal("NOW()"),
            mysql=lambda: sql.literal("NOW()"),
            mssql=lambda: sql.literal("GETDATE()"),
            or_else=lambda: sql.literal("CURRENT_TIMESTAMP"),
        )
        self.for_update: Fragment = sql.on_dialect_or_else(
            mssql=lambda: sql.literal(""),
            sqlite=lambda: sql.literal(""),
            or_else=lambda: sql.literal("FOR UPDATE"),
        )
        self.update_lock: Fragment = sql.on_dialect_or_else(
            mssql=lambda: sql.literal("WITH (UPDLOCK)"), or_else=lambda: sql.literal("")
        )
        # At MySQL's default REPEATABLE READ a plain SELECT reads the transaction's
        # snapshot, and misses a conflicting row committed after it began.
        self.missed_duplicate_lock: Fragment | None = sql.on_dialect_or_else(
            mysql=lambda: sql.literal("LOCK IN SHARE MODE"), or_else=lambda: None
        )
        # Like update_lock and for_update, but skips locked rows. REPEATABLEREAD keeps
        # SQL Server's READPAST valid at any session isolation level.
        self.skip_locked_hint: Fragment = sql.on_dialect_or_else(
            mssql=lambda: sql.literal("WITH (UPDLOCK, READPAST, REPEATABLEREAD)"),
            or_else=lambda: sql.literal(""),
        )
        self.for_update_skip_locked: Fragment = sql.on_dialect_or_else(
            mssql=lambda: sql.literal(""),
            sqlite=lambda: sql.literal(""),
            or_else=lambda: sql.literal("FOR UPDATE SKIP LOCKED"),
        )
        self.messages_table = f"{prefix}_messages"
        self.replies_table = f"{prefix}_replies"
        # save_reply locks a row before its index entries, the reverse of the claim query,
        # so waiting for it can deadlock. The shard index keeps the claim from locking
        # other runners' messages, which their claims would then skip.
        self.claim_hint: Fragment = sql.on_dialect_or_else(
            mssql=lambda: sql(
                "WITH (UPDLOCK, READPAST, READCOMMITTEDLOCK, ROWLOCK, INDEX({}))",
                sql.identifier(f"{self.messages_table}_shard_idx"),
            ),
            or_else=lambda: sql.literal(""),
        )
        reply_join = (
            "r.kind as reply_kind, r.payload as reply_payload, r.sequence as reply_sequence"
        )
        if self.ids_as_text:
            message_columns = (
                f"{self._id_as('m.id', 'id')}, m.message_id, m.shard_id, m.entity_type, "
                "m.entity_id, m.kind, m.tag, m.payload, m.headers, m.trace_id, m.span_id, "
                f"m.sampled, m.processed, {self._id_as('m.request_id', 'request_id')}, "
                f"{self._id_as('m.reply_id', 'reply_id')}, "
                f"{self._id_as('m.last_reply_id', 'last_reply_id')}, m.last_read, m.deliver_at"
            )
        else:
            message_columns = "m.*"
        self.message_columns = sql.unsafe(message_columns)
        self.id_column = sql.unsafe(self._id_as("id", "id"))
        self.reply_columns = sql.unsafe(
            f"{self._id_as('id', 'id')}, kind, {self._id_as('request_id', 'request_id')}, "
            "payload, sequence"
        )
        self.duplicate_columns = sql.unsafe(
            f"{self._id_as('m.id', 'id')}, {self._id_as('r.id', 'reply_id')}, {reply_join}"
        )
        self.message_join_columns = sql.unsafe(
            f"{message_columns}, {self._id_as('r.id', 'reply_reply_id')}, {reply_join}"
        )

    def _id_as(self, column: str, alias: str) -> str:
        return f"CAST({column} AS TEXT) AS {alias}" if self.ids_as_text else f"{column} AS {alias}"

    def wrap_string(self, text: str) -> str:
        return f"N'{text}'" if self.sql.dialect == "mssql" else f"'{text}'"

    def shard_list(self, shard_ids: Sequence[str]) -> Statement[Any]:
        return self.sql.unsafe(",".join(self.wrap_string(s) for s in shard_ids))

    def may_have_legacy_row(self, primary_key: str) -> bool:
        """SQLite's ``message_id`` stored over-long keys as text before
        digests; those rows are read by the plain key too."""
        return not self.message_id_enforces_width and js_length(primary_key) > _MESSAGE_ID_WIDTH

    def sampled(self, sampled: bool | None) -> object:
        if sampled is None:
            return None
        return sampled if self.supports_booleans else int(sampled)

    def envelope_row(
        self, envelope: EnvelopeEncoded, message_id: str | None, deliver_at: int | None
    ) -> dict[str, object]:
        address = envelope["address"]
        shard = f"{address['shardId']['group']}:{address['shardId']['id']}"
        common: dict[str, object] = {
            "message_id": message_id,
            "shard_id": shard,
            "entity_type": address["entityType"],
            "entity_id": address["entityId"],
            "deliver_at": deliver_at,
        }
        match envelope["_tag"]:
            case "Request":
                return {
                    "id": envelope["requestId"],
                    **common,
                    "kind": _REQUEST,
                    "tag": envelope["tag"],
                    "payload": _json_text.stringify(envelope["payload"]),
                    "headers": _json_text.stringify(dict(envelope["headers"])),
                    "trace_id": envelope.get("traceId"),
                    "span_id": envelope.get("spanId"),
                    "sampled": self.sampled(envelope.get("sampled")),
                    "request_id": envelope["requestId"],
                    "reply_id": None,
                }
            case "AckChunk":
                return {
                    "id": envelope["id"],
                    **common,
                    "kind": _ACK_CHUNK,
                    "tag": None,
                    "payload": None,
                    "headers": None,
                    "trace_id": None,
                    "span_id": None,
                    "sampled": None,
                    "request_id": envelope["requestId"],
                    "reply_id": envelope["replyId"],
                }
            case "Interrupt":
                return {
                    "id": envelope["id"],
                    **common,
                    "kind": _INTERRUPT,
                    "tag": None,
                    "payload": None,
                    "headers": None,
                    "trace_id": None,
                    "span_id": None,
                    "sampled": None,
                    "request_id": envelope["requestId"],
                    "reply_id": None,
                }

    def select_by_message_id(
        self, message_id: str, lock: Fragment | None = None
    ) -> Effect[Sequence[Row], SqlError]:
        return self.sql(
            "SELECT {} FROM {} m LEFT JOIN {} r ON r.id = m.last_reply_id WHERE {} {}",
            self.duplicate_columns,
            self.messages,
            self.replies,
            key_equals(self.sql, "m.message_id", message_id),
            self.sql.literal("") if lock is None else lock,
        )

    def insert_envelope(
        self, row: Mapping[str, object], message_id: str
    ) -> Effect[Sequence[Row], SqlError]:
        """Inserts the request ``row`` unless one with ``message_id`` is
        stored, giving that one (with its last reply) when it is."""
        sql = self.sql
        if sql.dialect == "mysql":
            return self.insert_mysql(row, message_id)
        if sql.dialect == "mssql":
            return self.insert_unless_exists(
                message_id,
                sql(
                    "MERGE {} WITH (HOLDLOCK) AS target USING (SELECT {} as message_id) AS source "
                    "ON " + mssql_match("message_id") + " WHEN NOT MATCHED THEN INSERT {} "
                    "OUTPUT inserted.id;",
                    self.messages,
                    message_id,
                    sql.insert(row),
                ).map(lambda rows: len(rows) > 0),
            )
        return self.insert_unless_exists(
            message_id,
            sql(
                "INSERT INTO {} {} ON CONFLICT (message_id) DO NOTHING RETURNING 1 AS inserted",
                self.messages,
                sql.insert(row),
            ).map(lambda rows: len(rows) > 0),
        )

    def insert_mysql(
        self, row: Mapping[str, object], message_id: str, attempt: int = 1
    ) -> Effect[Sequence[Row], SqlError]:
        """Not ``INSERT IGNORE``, which also ignores a taken id and cuts
        values that are too long. MySQL may report either key when both are
        taken, so this looks for ``message_id`` whichever one failed."""

        def taken(error: SqlError) -> Effect[Sequence[Row], SqlError]:
            def existing(rows: Sequence[Row]) -> Effect[Sequence[Row], SqlError]:
                if rows:
                    return succeed(rows)
                if attempt < _MAX_INSERT_ATTEMPTS:
                    return self.insert_mysql(row, message_id, attempt + 1)
                return fail(error)

            return self.select_duplicate(message_id).flat_map(existing)

        insert = self.sql("INSERT INTO {} {}", self.messages, self.sql.insert(row))
        return insert.as_(list[Row]()).catch_if(
            lambda error: isinstance(error.reason, UniqueViolation), taken
        )

    def select_duplicate(self, message_id: str) -> Effect[Sequence[Row], SqlError]:
        """The stored row an insert conflicted with. Effect locks every such
        row on MySQL; this locks only one the plain read missed. Until its
        transaction ends, the lock blocks saves of the request's replies:
        one a caller waits for would hang, and two transactions that each
        find the duplicate and then reply to it would deadlock."""
        lock = self.missed_duplicate_lock
        found = self.select_by_message_id(message_id)
        if lock is None:
            return found
        return found.flat_map(
            lambda rows: succeed(rows) if rows else self.select_by_message_id(message_id, lock)
        )

    def insert_unless_exists(
        self, message_id: str, insert: Effect[bool, SqlError], attempt: int = 1
    ) -> Effect[Sequence[Row], SqlError]:
        """Runs ``insert``, which says whether it stored the row, and gives
        the stored row of ``message_id`` when it did not. ``delete_processed``
        can delete that row before it is read, so the insert runs again
        rather than report a save that stored nothing."""

        def existing(rows: Sequence[Row]) -> Effect[Sequence[Row], SqlError]:
            if rows:
                return succeed(rows)
            if attempt < _MAX_INSERT_ATTEMPTS:
                return self.insert_unless_exists(message_id, insert, attempt + 1)
            return fail(
                SqlError(
                    reason=UnknownError(
                        cause=None,
                        message=f"Message {message_id} conflicted with a row that was "
                        "deleted before it could be read",
                        operation="saveEnvelope",
                    )
                )
            )

        return insert.flat_map(
            lambda stored: (
                succeed([]) if stored else self.select_duplicate(message_id).flat_map(existing)
            )
        )

    def limit_fragment(self, limit: int | None) -> Fragment:
        """``LIMIT``; SQL Server limits only with ``OFFSET`` / ``FETCH``,
        which needs the statement's ``ORDER BY``."""
        sql = self.sql
        if limit is None:
            return sql.literal("")
        if sql.dialect == "mssql":
            return sql.unsafe(f"OFFSET 0 ROWS FETCH NEXT {int(limit)} ROWS ONLY")
        return sql.unsafe(f"LIMIT {int(limit)}")

    def lock_request(
        self, request_id: str, filter: Fragment | None = None
    ) -> Effect[Sequence[Row], SqlError]:
        """Locks the request's row. Writes to a request's replies lock it
        first, in ``delete_processed``'s order, so they cannot deadlock with
        it; no row means it was deleted, or does not match ``filter``. A
        claim on SQL Server reads replies while it holds message locks, so
        there writers also write a request's other messages before its
        replies."""
        return self.idle_timeout.first(
            self.sql(
                "SELECT 1 FROM {} {} WHERE id = {} {} {}",
                self.messages,
                self.update_lock,
                request_id,
                self.sql.literal("") if filter is None else filter,
                self.for_update,
            )
        )

    def update_family(
        self, request_id: str, assignments: Fragment, filter: Fragment | None = None
    ) -> Effect[object, SqlError]:
        """Updates the request's row and the rows of its envelopes. Its
        caller holds ``lock_request``, and SQL Server can scan the clustered
        index of a small table, waiting for other requests' rows while it
        does: two callers would deadlock. So this forces the request_id
        index."""
        sql = self.sql
        matching = sql.literal("") if filter is None else filter
        if sql.dialect == "mssql":
            return sql(
                "UPDATE m SET {} FROM {} m WITH (INDEX({})) WHERE m.request_id = {} {}",
                assignments,
                self.messages,
                sql.identifier(f"{self.messages_table}_request_id_idx"),
                request_id,
                matching,
            ).unprepared
        return sql(
            "UPDATE {} SET {} WHERE request_id = {} {}",
            self.messages,
            assignments,
            request_id,
            matching,
        ).unprepared

    def mark_acks_processed(self, request_id: str) -> Effect[object, SqlError]:
        return self.update_family(
            request_id,
            self.sql("processed = {}", self.true),
            self.sql("AND processed = {} AND kind = {}", self.false, self.kind_ack_chunk),
        )

    def delete_replies(self, request_id: str) -> Effect[object, SqlError]:
        """Deletes the request's replies, in a transaction of this storage
        that holds ``lock_request``."""
        sql = self.sql
        if sql.dialect == "mssql":
            return sql(
                "DELETE r FROM {} r WITH (INDEX({})) WHERE r.request_id = {}",
                self.replies,
                sql.identifier(f"{self.replies_table}_request_lookup_idx"),
                request_id,
            )
        by_request = sql("DELETE FROM {} WHERE request_id = {}", self.replies, request_id)
        if sql.dialect != "mysql":
            return by_request

        # Deleting by request_id takes gap locks that deadlock with replies to other
        # requests, so find the ids unlocked and delete by unique id. In a caller's
        # transaction that read may use an older snapshot and miss replies.
        def by_id(rows: Sequence[Row]) -> Effect[object, SqlError]:
            if not rows:
                return succeed(None)
            ids = sql.unsafe(",".join(str(int(str(row["id"]))) for row in rows))
            return sql("DELETE FROM {} WHERE id IN ({})", self.replies, ids).unprepared

        def delete(transaction: Option[TransactionLevel]) -> Effect[object, SqlError]:
            if transaction is not None and transaction.value.depth > 0:
                return by_request
            return sql(
                "SELECT id FROM {} WHERE request_id = {}", self.replies, request_id
            ).flat_map(by_id)

        return service_option(sql.transaction_service).flat_map(delete)

    def delete_requests(self, ids: Fragment) -> Effect[object, SqlError]:
        """Deletes every message and reply of the requests ``ids``."""
        sql = self.sql
        request_index = sql.identifier(f"{self.messages_table}_request_id_idx")
        lookup_index = sql.identifier(f"{self.replies_table}_request_lookup_idx")
        if sql.dialect == "mssql":
            # Messages before replies: see lock_request
            return sql(
                "DELETE m FROM {} m WITH (INDEX({})) WHERE m.request_id IN ({})",
                self.messages,
                request_index,
                ids,
            ).and_then(
                sql(
                    "DELETE r FROM {} r WITH (INDEX({})) WHERE r.request_id IN ({})",
                    self.replies,
                    lookup_index,
                    ids,
                )
            )
        if sql.dialect == "mysql":
            # A scanning DELETE locks every row it reads and can deadlock. MySQL ignores
            # FORCE INDEX here, so an optimizer hint keeps it on the index. Servers
            # without hints (before 8.0.20, MariaDB) rely on READ COMMITTED.
            return sql(
                "DELETE /*+ INDEX({} {}) */ FROM {} WHERE request_id IN ({})",
                self.replies,
                lookup_index,
                self.replies,
                ids,
            ).and_then(
                sql(
                    "DELETE /*+ INDEX({} {}) */ FROM {} WHERE request_id IN ({})",
                    self.messages,
                    request_index,
                    self.messages,
                    ids,
                )
            )
        return sql("DELETE FROM {} WHERE request_id IN ({})", self.replies, ids).and_then(
            sql("DELETE FROM {} WHERE request_id IN ({})", self.messages, ids)
        )

    def delete_entity(self, entity: Fragment) -> Effect[object, SqlError]:
        """Deletes every message and reply of the address ``entity`` selects."""
        sql = self.sql
        if sql.dialect == "mssql":
            # Messages before replies: see lock_request
            return sql(
                "DECLARE @deleted TABLE (id BIGINT PRIMARY KEY); "
                "DELETE FROM {} OUTPUT deleted.id INTO @deleted WHERE {}; "
                "DELETE r FROM {} r WITH (INDEX({})) "
                "WHERE r.request_id IN (SELECT id FROM @deleted);",
                self.messages,
                entity,
                self.replies,
                sql.identifier(f"{self.replies_table}_request_lookup_idx"),
            )
        replies = sql(
            "DELETE FROM {} WHERE request_id IN (SELECT id FROM {} WHERE {})",
            self.replies,
            self.messages,
            entity,
        )
        return self.idle_timeout.first(replies).and_then(
            sql("DELETE FROM {} WHERE {}", self.messages, entity)
        )

    def lock_deletable(self, eligible: Fragment, limit: int) -> Effect[Sequence[Row], SqlError]:
        """Locks up to ``limit`` eligible requests, skipping locked ones,
        since waiting can deadlock on MySQL's gap locks. Ordering by
        ``last_reply_id`` keeps the query on the retention index."""
        sql = self.sql
        if sql.dialect == "mysql":
            # A MySQL locking scan also locks ineligible rows, in the opposite order to
            # lock_request, so find candidates unlocked, then lock them by id and
            # check them again
            def lock(candidates: Sequence[Row]) -> Effect[Sequence[Row], SqlError]:
                if not candidates:
                    return succeed(candidates)
                return sql(
                    "SELECT id FROM {} FORCE INDEX (id) WHERE id IN ({}) AND {} "
                    "FOR UPDATE SKIP LOCKED",
                    self.messages,
                    sql.unsafe(",".join(str(int(str(row["id"]))) for row in candidates)),
                    eligible,
                )

            return sql(
                "SELECT id FROM {} WHERE {} ORDER BY last_reply_id ASC {}",
                self.messages,
                eligible,
                self.limit_fragment(limit),
            ).flat_map(lock)
        return self.idle_timeout.first(
            sql(
                "SELECT {} FROM {} {} WHERE {} ORDER BY last_reply_id ASC {} {}",
                self.id_column,
                self.messages,
                self.skip_locked_hint,
                eligible,
                self.limit_fragment(limit),
                self.for_update_skip_locked,
            )
        )

    def cleanup_isolation[A, E, R](self, effect: Effect[A, E, R]) -> Effect[A, E, R]:
        """Gap locks at MySQL's default REPEATABLE READ let a scanning
        ``DELETE`` deadlock with ``save_reply``. READ COMMITTED takes none,
        but the server rejects it with ``binlog_format`` ``STATEMENT``. A
        caller's transaction keeps its level."""
        if self.sql.dialect != "mysql":
            return effect
        return effect.pipe(
            provide_service(BeginTransaction, "SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        )

    def address_filter(self, addresses: Sequence[EntityAddress], prefix: str) -> Fragment:
        sql = self.sql
        return sql.or_(
            [
                sql.and_(
                    [
                        sql(f"{prefix}shard_id = {{}}", shard),  # pyright: ignore[reportArgumentType]
                        key_equals(sql, f"{prefix}entity_type", entity_type),
                        key_in(sql, f"{prefix}entity_id", ids),
                    ]
                )
                for shard, entity_type, ids in _group_addresses(addresses)
            ]
        )

    def unprocessed_rows(
        self,
        shard_ids: Sequence[str],
        now: int,
        limit: int | None,
        addresses: Sequence[EntityAddress] | None,
    ) -> Effect[Sequence[Row], SqlError]:
        sql = self.sql
        address_filter = (
            sql.literal("")
            if addresses is None
            else sql("AND ({})", self.address_filter(addresses, "m."))
        )
        limit_fragment = self.limit_fragment(limit)
        deliverable = sql.unsafe(str(now))
        if sql.dialect == "pg":
            # One autocommit statement, not a transaction, so it needs no idle timeout.
            return sql(
                "WITH messages AS ("
                "UPDATE {} m SET last_read = {} FROM ("
                "SELECT m.* FROM {} m WHERE m.shard_id IN ({}) {} "
                "AND NOT EXISTS (SELECT 1 FROM {} WHERE request_id = m.request_id "
                "AND (kind = {} OR acked = {})) "
                "AND m.processed = {} "
                "AND (m.last_read IS NULL OR m.last_read < {}) "
                "AND (m.deliver_at IS NULL OR m.deliver_at <= {}) "
                "ORDER BY m.rowid ASC {} FOR UPDATE"
                ") AS ids LEFT JOIN {} r ON r.id = ids.last_reply_id "
                "WHERE m.id = ids.id "
                "RETURNING ids.*, r.id as reply_reply_id, r.kind as reply_kind, "
                "r.payload as reply_payload, r.sequence as reply_sequence"
                ") SELECT * FROM messages ORDER BY rowid ASC",
                self.messages,
                self.now,
                self.messages,
                self.shard_list(shard_ids),
                address_filter,
                self.replies,
                self.kind_with_exit,
                self.false,
                self.false,
                self.ten_minutes_ago,
                deliverable,
                limit_fragment,
                self.replies,
            )
        select = sql(
            "SELECT {} FROM {} m {} LEFT JOIN {} r ON r.id = m.last_reply_id "
            "WHERE m.shard_id IN ({}) {} "
            "AND NOT EXISTS (SELECT 1 FROM {} WHERE request_id = m.request_id "
            "AND (kind = {} OR acked = {})) "
            "AND processed = {} "
            "AND (m.last_read IS NULL OR m.last_read < {}) "
            "AND (m.deliver_at IS NULL OR m.deliver_at <= {}) "
            "ORDER BY m.rowid ASC {} {}",
            self.message_join_columns,
            self.messages,
            self.claim_hint,
            self.replies,
            self.shard_list(shard_ids),
            address_filter,
            self.replies,
            self.kind_with_exit,
            self.false,
            self.false,
            self.ten_minutes_ago,
            deliverable,
            limit_fragment,
            self.for_update,
        ).unprepared

        def claim(rows: Sequence[Row]) -> Effect[object, SqlError]:
            if not rows:
                return void
            ids = sql.unsafe(",".join(str(row["id"]) for row in rows))
            return sql(
                "UPDATE {} SET last_read = {} WHERE id IN ({})", self.messages, self.now, ids
            ).unprepared

        return sql.with_transaction(select.tap(claim))

    def reset_unprocessed(self, filter: Fragment) -> Effect[object, SqlError]:
        sql = self.sql
        if sql.dialect == "pg":
            # the claim query's lock order, so resets cannot deadlock with it
            return sql(
                "WITH messages AS (SELECT id FROM {} WHERE processed = {} AND {} "
                "ORDER BY rowid ASC FOR UPDATE) "
                "UPDATE {} SET last_read = NULL WHERE id IN (SELECT id FROM messages)",
                self.messages,
                self.false,
                filter,
                self.messages,
            )
        return sql(
            "UPDATE {} SET last_read = NULL WHERE processed = {} AND {}",
            self.messages,
            self.false,
            filter,
        )

    # --- EncodedStorage ---------------------------------------------------------------

    def save_envelope(
        self, envelope: EnvelopeEncoded, primary_key: str | None, deliver_at: int | None, /
    ) -> Effect[SaveResultEncoded, PersistenceError]:
        sql = self.sql

        def insert() -> Effect[Sequence[Row], SqlError]:
            if primary_key is not None:
                message_id = message_id_for_primary_key(primary_key)
                row = self.envelope_row(envelope, message_id, deliver_at)
                if not self.may_have_legacy_row(primary_key):
                    return self.insert_envelope(row, message_id)
                return self.select_by_message_id(primary_key).flat_map(
                    lambda rows: succeed(rows) if rows else self.insert_envelope(row, message_id)
                )
            row = self.envelope_row(envelope, None, deliver_at)
            plain = sql("INSERT INTO {} {}", self.messages, sql.insert(row)).unprepared.as_(
                list[Row]()
            )
            if envelope["_tag"] == "Request":
                return plain
            request_id = envelope["requestId"]
            acked_reply = envelope["replyId"] if envelope["_tag"] == "AckChunk" else None

            def locked(request: Sequence[Row]) -> Effect[Sequence[Row], SqlError]:
                # the request was deleted, so there is nothing left to acknowledge or interrupt
                if not request:
                    return succeed([])
                if acked_reply is None:
                    return plain
                return (
                    self.mark_acks_processed(request_id)
                    .and_then(
                        sql(
                            "UPDATE {} SET acked = {} WHERE id = {}",
                            self.replies,
                            self.true,
                            acked_reply,
                        )
                    )
                    .and_then(plain)
                )

            return sql.with_transaction(self.lock_request(request_id).flat_map(locked))

        def result(rows: Sequence[Row]) -> SaveResultEncoded:
            if not rows:
                return SAVE_SUCCESS
            row = rows[0]
            last: Encoded | None = None
            if row["reply_id"]:
                kind = row["reply_kind"]
                if kind is not None and int(str(kind)) == _WITH_EXIT:
                    last = {
                        "_tag": "WithExit",
                        "id": _str(row["reply_id"]),
                        "requestId": _str(row["id"]),
                        "exit": _parse(str(row["reply_payload"])),
                    }
                else:
                    last = {
                        "_tag": "Chunk",
                        "id": _str(row["reply_id"]),
                        "requestId": _str(row["id"]),
                        "sequence": int(str(row["reply_sequence"])),
                        "values": _parse(str(row["reply_payload"])),
                    }
            return DuplicateEncoded(
                original_id=Snowflake(int(str(row["id"]))), last_received_reply=last
            )

        return _refail(suspend(insert).map(result))

    def save_reply(self, reply: Encoded, /) -> Effect[None, PersistenceError]:
        sql = self.sql

        def run() -> Effect[object, SqlError]:
            if reply["_tag"] == "WithExit":
                kind: object = _WITH_EXIT
                payload = _json_text.stringify(reply["exit"])
                sequence: object = None
                update = self.update_family(
                    reply["requestId"],
                    sql("processed = {}, last_reply_id = {}", self.true, reply["id"]),
                )
            else:
                kind = None
                payload = _json_text.stringify(list(reply["values"]))
                sequence = reply["sequence"]
                update = sql(
                    "UPDATE {} SET last_reply_id = {} WHERE id = {}",
                    self.messages,
                    reply["id"],
                    reply["requestId"],
                ).unprepared
            row = {
                "id": reply["id"],
                "kind": kind,
                "request_id": reply["requestId"],
                "payload": payload,
                "sequence": sequence,
            }
            insert = sql("INSERT INTO {} {}", self.replies, sql.insert(row))

            def locked(request: Sequence[Row]) -> Effect[object, SqlError]:
                # the request was deleted, so there is nothing left to reply to
                if not request:
                    return succeed(None)
                return update.and_then(insert)

            return sql.with_transaction(self.lock_request(reply["requestId"]).flat_map(locked))

        return _refail(suspend(run).as_void())

    def clear_replies(
        self, request_id: Snowflake, /, *, expected_reply_id: Snowflake | None = None
    ) -> Effect[None, PersistenceError]:
        sql = self.sql
        id = str(request_id)
        # A guarded reset touches only rows stamped by the expected reply, so interrupts
        # received after it are kept (Effect #10629).
        stamped = (
            sql.literal("")
            if expected_reply_id is None
            else sql("AND last_reply_id = {}", str(expected_reply_id))
        )

        def body() -> Generator[Effect[Any, Any, Any], Any]:
            # Lock and check the current reply before changing any of the request's rows.
            current = yield from self.lock_request(id, stamped)
            if expected_reply_id is not None and not current:
                return
            # Acknowledgements are always deleted, because their chunks are.
            yield from sql(
                "DELETE FROM {} WHERE request_id = {} AND (kind = {} OR (kind = {} {}))",
                self.messages,
                id,
                self.kind_ack_chunk,
                self.kind_interrupt,
                stamped,
            )
            yield from sql(
                "UPDATE {} SET processed = {}, last_reply_id = NULL, last_read = NULL "
                "WHERE request_id = {} {}",
                self.messages,
                self.false,
                id,
                stamped,
            )
            yield from self.delete_replies(id)

        return _refail(sql.with_transaction(gen(body)))

    def request_id_for_primary_key(
        self, primary_key: str, /
    ) -> Effect[Snowflake | None, PersistenceError]:
        sql = self.sql

        def select(key: str) -> Effect[Sequence[Row], SqlError]:
            return sql(
                "SELECT {} FROM {} WHERE {}",
                self.id_column,
                self.messages,
                key_equals(sql, "message_id", key),
            )

        def legacy(rows: Sequence[Row]) -> Effect[Sequence[Row], SqlError]:
            if not rows and self.may_have_legacy_row(primary_key):
                return select(primary_key)
            return succeed(rows)

        return _refail(
            select(message_id_for_primary_key(primary_key))
            .flat_map(legacy)
            .map(lambda rows: Snowflake(int(str(rows[0]["id"]))) if rows else None)
        )

    def requests_for_address(
        self, *, address: EntityAddress, tag: str
    ) -> Effect[list[PartialRequestEncoded], PersistenceError]:
        def exact(rows: Sequence[Row]) -> list[PartialRequestEncoded]:
            # The columns' collations may ignore case, accents or trailing spaces.
            return [
                _request_from_row(row)
                for row in rows
                if row["entity_type"] == address.entity_type
                and row["entity_id"] == address.entity_id
                and row["tag"] == tag
            ]

        return _refail(
            self.sql(
                "SELECT {} FROM {} m WHERE m.entity_type = {} AND m.entity_id = {} "
                "AND m.tag = {} AND m.kind = {}",
                self.message_columns,
                self.messages,
                address.entity_type,
                address.entity_id,
                tag,
                self.kind_request,
            ).map(exact)
        )

    def replies_for(self, request_ids: Sequence[str], /) -> Effect[list[Encoded], PersistenceError]:
        # exits, and chunks not acknowledged yet
        sql = self.sql
        return _refail(
            sql(
                "SELECT {} FROM {} WHERE request_id IN ({}) "
                "AND (kind = {} OR (kind IS NULL AND acked = {})) ORDER BY rowid ASC",
                self.reply_columns,
                self.replies,
                sql.unsafe(",".join(str(int(i)) for i in request_ids)),
                self.kind_with_exit,
                self.false,
            ).unprepared.map(lambda rows: [_reply_from_row(r) for r in rows])
        )

    def replies_for_unfiltered(
        self, request_ids: Sequence[str], /
    ) -> Effect[list[Encoded], PersistenceError]:
        sql = self.sql
        return _refail(
            sql(
                "SELECT {} FROM {} WHERE request_id IN ({}) ORDER BY rowid ASC",
                self.reply_columns,
                self.replies,
                sql.unsafe(",".join(str(int(i)) for i in request_ids)),
            ).unprepared.map(lambda rows: [_reply_from_row(r) for r in rows])
        )

    def unprocessed_messages(
        self,
        shard_ids: Sequence[str],
        now: int,
        /,
        *,
        limit: int | None = None,
        addresses: Sequence[EntityAddress] | None = None,
    ) -> Effect[list[EncodedMessage], PersistenceError]:
        if addresses is not None and len(addresses) == 0:
            return succeed([])
        return _refail(
            self.unprocessed_rows(shard_ids, now, limit, addresses).map(
                lambda rows: [_message_from_row(r) for r in rows]
            )
        )

    def unprocessed_messages_by_id(
        self, message_ids: Sequence[Snowflake], now: int, /
    ) -> Effect[list[EncodedMessage], PersistenceError]:
        sql = self.sql
        return _refail(
            sql(
                "SELECT {} FROM {} m LEFT JOIN {} r ON r.id = m.last_reply_id "
                "WHERE m.id IN ({}) "
                "AND NOT EXISTS (SELECT 1 FROM {} WHERE request_id = m.request_id "
                "AND (kind = {} OR acked = {})) "
                "AND m.processed = {} "
                "AND (m.deliver_at IS NULL OR m.deliver_at <= {}) "
                "ORDER BY m.rowid ASC",
                self.message_join_columns,
                self.messages,
                self.replies,
                sql.unsafe(",".join(str(int(i)) for i in message_ids)),
                self.replies,
                self.kind_with_exit,
                self.false,
                self.false,
                sql.unsafe(str(now)),
            ).unprepared.map(lambda rows: [_message_from_row(r) for r in rows])
        )

    def reset_requests(self, request_ids: Sequence[Snowflake], /) -> Effect[None, PersistenceError]:
        if not request_ids:
            return void
        sql = self.sql
        return _refail(
            sql(
                "UPDATE {} SET last_read = NULL WHERE processed = {} AND {}",
                self.messages,
                self.false,
                sql.in_("id", [str(i) for i in request_ids]),
            ).as_void()
        )

    def reset_addresses(
        self, addresses: Sequence[EntityAddress], /
    ) -> Effect[None, PersistenceError]:
        if not addresses:
            return void
        filter = self.sql("({})", self.address_filter(addresses, ""))
        return _refail(self.reset_unprocessed(filter).as_void())

    def clear_address(self, address: EntityAddress, /) -> Effect[None, PersistenceError]:
        sql = self.sql
        entity = sql.and_(
            [
                key_equals(sql, "entity_type", address.entity_type),
                key_equals(sql, "entity_id", address.entity_id),
            ]
        )
        return _refail(sql.with_transaction(self.delete_entity(entity)).as_void())

    def delete_processed(
        self, *, entity_type: str, completed_before: float, limit: int
    ) -> Effect[int, PersistenceError]:
        sql = self.sql
        # No signed snowflake id is at or before this. Also covers -inf and NaN.
        if not completed_before > snowflake_.EPOCH_MILLIS - _SNOWFLAKE_SPAN:
            return succeed(0)
        # Reply timestamps are whole milliseconds, so round up. Every signed snowflake
        # id is below the cap, which also covers inf.
        cap = snowflake_.EPOCH_MILLIS + _SNOWFLAKE_SPAN
        timestamp = cap if completed_before >= cap else math.ceil(completed_before)
        cutoff = snowflake_.make(machine_id=MachineId(0), sequence=0, timestamp=timestamp)
        eligible = sql(
            "{} AND kind = {} AND processed = {} AND last_reply_id < {}",
            key_equals(sql, "entity_type", entity_type),
            self.kind_request,
            self.true,
            sql.unsafe(str(cutoff)),
        )

        def delete(rows: Sequence[Row]) -> Effect[int, SqlError]:
            if not rows:
                return succeed(0)
            ids = sql.unsafe(",".join(str(int(str(row["id"]))) for row in rows))
            return self.delete_requests(ids).as_(len(rows))

        # locked, so a concurrent clear_replies cannot reset them first
        locked = self.lock_deletable(eligible, limit).flat_map(delete)
        return _refail(self.cleanup_isolation(sql.with_transaction(locked)))

    def reset_shards(self, shard_ids: Sequence[str], /) -> Effect[None, PersistenceError]:
        filter = self.sql("shard_id IN ({})", self.shard_list(shard_ids))
        return _refail(self.reset_unprocessed(filter).as_void())

    def with_transaction[A, E, R](self, effect: Effect[A, E, R], /) -> Effect[A, E, R]:
        require_effect(effect, "effect")

        def defect(cause: Cause[Any]) -> Effect[A, E, R]:
            found = cause.find_recoverable_error()
            if isinstance(found, Fail) and is_sql_error(found.error):
                return die(found.error)
            return fail_cause(found if not isinstance(found, Fail) else cause)

        return self.sql.with_transaction(self.idle_timeout.kept_alive(effect)).catch_cause(defect)


def _refail[A](effect: Effect[A, Any]) -> Effect[A, PersistenceError]:
    return PersistenceError.refail(effect).with_tracer_enabled(False)


def make_encoded_storage(
    *, prefix: str = "cluster", shard_lock_expiration: DurationInput | None = None
) -> Effect[EncodedStorage, Never, SqlClient]:
    """The driver on the tables of ``prefix`` (already migrated). On
    PostgreSQL, ``shard_lock_expiration`` bounds how long the transactions of
    a runner that stopped answering keep their row locks; without it nothing
    does. The layers take it from ``ShardingConfig``."""
    expiration = None if shard_lock_expiration is None else from_input_unsafe(shard_lock_expiration)
    return SqlClient().map(lambda sql: _Storage(sql.without_transforms(), prefix, expiration))


def make(
    *, prefix: str = "cluster", shard_lock_expiration: DurationInput | None = None
) -> Effect[MessageStorageService, Never, SqlClient | snowflake_.Generator]:
    """Run the migrations, then a message storage on the tables
    (``shard_lock_expiration`` as in ``make_encoded_storage``)."""
    return (
        run_migrations(prefix=prefix)
        .flat_map(
            lambda _: make_encoded_storage(
                prefix=prefix, shard_lock_expiration=shard_lock_expiration
            )
        )
        .flat_map(make_encoded)
    )


def _create_messages(sql: SqlClientService, table: str) -> Effect[object, SqlError]:
    messages = sql.identifier(table)
    return sql.on_dialect_or_else(
        mssql=lambda: sql(
            "IF OBJECT_ID(N'{}', N'U') IS NULL CREATE TABLE {} ("
            "id BIGINT PRIMARY KEY, rowid BIGINT IDENTITY(1,1), message_id VARCHAR(255), "
            "shard_id VARCHAR(50) NOT NULL, entity_type VARCHAR(150) NOT NULL, "
            "entity_id VARCHAR(255) NOT NULL, kind INT NOT NULL, tag VARCHAR(50), "
            "payload NVARCHAR(MAX), headers NVARCHAR(MAX), trace_id VARCHAR(32), "
            "span_id VARCHAR(16), sampled BIT, processed BIT NOT NULL DEFAULT 0, "
            "request_id BIGINT NOT NULL, reply_id BIGINT, last_reply_id BIGINT, "
            "last_read DATETIME, deliver_at BIGINT, "
            "INDEX {} UNIQUE (message_id) WHERE message_id IS NOT NULL)",
            messages,
            messages,
            sql.identifier(f"{table}_message_id_idx"),
        ),
        mysql=lambda: sql(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id BIGINT NOT NULL, rowid BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, "
            "message_id VARCHAR(255), shard_id VARCHAR(50) NOT NULL, "
            "entity_type VARCHAR(150) NOT NULL, entity_id VARCHAR(255) NOT NULL, "
            "kind INT NOT NULL, tag VARCHAR(50), payload TEXT, headers TEXT, "
            "trace_id VARCHAR(32), span_id VARCHAR(16), sampled BOOLEAN, "
            "processed BOOLEAN NOT NULL DEFAULT FALSE, request_id BIGINT NOT NULL, "
            "reply_id BIGINT, last_reply_id BIGINT, last_read DATETIME, deliver_at BIGINT, "
            "UNIQUE (id), UNIQUE (message_id))",
            messages,
        ),
        pg=lambda: sql(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id BIGINT PRIMARY KEY, rowid BIGSERIAL, message_id VARCHAR(255), "
            "shard_id VARCHAR(50) NOT NULL, entity_type VARCHAR(150) NOT NULL, "
            "entity_id VARCHAR(255) NOT NULL, kind INT NOT NULL, tag VARCHAR(50), "
            "payload TEXT, headers TEXT, trace_id VARCHAR(32), span_id VARCHAR(16), "
            "sampled BOOLEAN, processed BOOLEAN NOT NULL DEFAULT FALSE, "
            "request_id BIGINT NOT NULL, reply_id BIGINT, last_reply_id BIGINT, "
            "last_read TIMESTAMP, deliver_at BIGINT, UNIQUE (message_id))",
            messages,
        ),
        or_else=lambda: sql(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id INTEGER PRIMARY KEY, message_id TEXT, shard_id TEXT NOT NULL, "
            "entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, kind INTEGER NOT NULL, "
            "tag TEXT, payload TEXT, headers TEXT, trace_id TEXT, span_id TEXT, "
            "sampled BOOLEAN, processed BOOLEAN NOT NULL DEFAULT FALSE, "
            "request_id INTEGER NOT NULL, reply_id INTEGER, last_reply_id INTEGER, "
            "last_read TEXT, deliver_at INTEGER, UNIQUE (message_id))",
            messages,
        ),
    )


def _create_replies(sql: SqlClientService, table: str) -> Effect[object, SqlError]:
    replies = sql.identifier(table)
    return sql.on_dialect_or_else(
        mssql=lambda: sql(
            "IF OBJECT_ID(N'{}', N'U') IS NULL CREATE TABLE {} ("
            "id BIGINT PRIMARY KEY, rowid BIGINT IDENTITY(1,1), kind INT, "
            "request_id BIGINT NOT NULL, payload NVARCHAR(MAX) NOT NULL, sequence INT, "
            "acked BIT NOT NULL DEFAULT 0, "
            "INDEX {} UNIQUE (request_id, kind) WHERE kind IS NOT NULL, "
            "INDEX {} UNIQUE (request_id, sequence) WHERE sequence IS NOT NULL)",
            replies,
            replies,
            sql.identifier(f"{table}_one_exit"),
            sql.identifier(f"{table}_sequence"),
        ),
        mysql=lambda: sql(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id BIGINT NOT NULL, rowid BIGINT AUTO_INCREMENT PRIMARY KEY, kind INT, "
            "request_id BIGINT NOT NULL, payload TEXT NOT NULL, sequence INT, "
            "acked BOOLEAN NOT NULL DEFAULT FALSE, UNIQUE (id), UNIQUE (request_id, kind), "
            "UNIQUE (request_id, sequence))",
            replies,
        ),
        pg=lambda: sql(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id BIGINT PRIMARY KEY, rowid BIGSERIAL, kind INT, request_id BIGINT NOT NULL, "
            "payload TEXT NOT NULL, sequence INT, acked BOOLEAN NOT NULL DEFAULT FALSE, "
            "UNIQUE (request_id, kind), UNIQUE (request_id, sequence))",
            replies,
        ),
        or_else=lambda: sql(
            "CREATE TABLE IF NOT EXISTS {} ("
            "id INTEGER PRIMARY KEY, kind INTEGER, request_id INTEGER NOT NULL, "
            "payload TEXT NOT NULL, sequence INTEGER, acked BOOLEAN NOT NULL DEFAULT FALSE, "
            "UNIQUE (request_id, kind), UNIQUE (request_id, sequence))",
            replies,
        ),
    )


def _index(sql: SqlClientService, name: str, table: str, columns: str) -> Effect[object, SqlError]:
    index = sql.identifier(name)
    target = sql.identifier(table)
    cols = sql.unsafe(columns)
    return sql.on_dialect_or_else(
        # looked up on its own table: a same-named index on another one is not it
        mssql=lambda: sql(
            "IF NOT EXISTS (SELECT * FROM sys.indexes WHERE name = {} "
            "AND object_id = OBJECT_ID({})) CREATE INDEX {} ON {} ({})",
            name,
            table,
            index,
            target,
            cols,
        ),
        # MySQL has no IF NOT EXISTS for indexes: an existing one fails
        mysql=lambda: sql("CREATE INDEX {} ON {} ({})", index, target, cols).unprepared.ignore(
            log=False
        ),
        or_else=lambda: sql("CREATE INDEX IF NOT EXISTS {} ON {} ({})", index, target, cols),
    )


_EXACT_COLUMNS: Final[tuple[tuple[LiteralString, LiteralString, LiteralString], ...]] = (
    ("message_id", "255", "NULL"),
    ("shard_id", "50", "NOT NULL"),
    ("entity_type", "150", "NOT NULL"),
    ("entity_id", "255", "NOT NULL"),
)


def _exact_keys_mysql(sql: SqlClientService, table: str) -> Effect[object, SqlError]:
    columns = ", ".join(
        f"MODIFY {name} VARCHAR({width}) {MYSQL_EXACT_TEXT} {null}"
        for name, width, null in _EXACT_COLUMNS
    )
    return sql("ALTER TABLE {} " + columns, sql.identifier(table))


def _exact_keys_mssql(sql: SqlClientService, table: str) -> Effect[object, SqlError]:
    """``NVARCHAR`` in a ``BIN2`` collation; ``message_id``'s length is in
    its unique index, which ignores trailing spaces under every collation.
    The indexes on the columns are dropped first: a column in an index
    cannot change."""
    messages = sql.identifier(table)
    message_id_index = sql.identifier(f"{table}_message_id_idx")
    shard_index = sql.identifier(f"{table}_shard_idx")

    def body() -> Generator[Effect[Any, Any, Any], Any]:
        yield from sql("DROP INDEX {} ON {}", message_id_index, messages)
        yield from sql("DROP INDEX {} ON {}", shard_index, messages)
        for name, width, null in _EXACT_COLUMNS:
            yield from sql(
                "ALTER TABLE {} ALTER COLUMN {} " + f"NVARCHAR({width}) {MSSQL_EXACT_TEXT} {null}",
                messages,
                sql.identifier(name),
            )
        yield from sql("ALTER TABLE {} ADD message_id_length AS DATALENGTH(message_id)", messages)
        yield from sql(
            "CREATE UNIQUE INDEX {} ON {} (message_id, message_id_length) "
            "WHERE message_id IS NOT NULL",
            message_id_index,
            messages,
        )
        yield from sql(
            "CREATE INDEX {} ON {} (shard_id, processed, last_read, deliver_at)",
            shard_index,
            messages,
        )

    return gen(body)


def _checked_index(
    sql: SqlClientService,
    name: str,
    table: str,
    columns: str,
    mysql_columns: str | None = None,
) -> Effect[object, SqlError]:
    """``_index``, but a failure on MySQL fails the migration."""
    if sql.dialect != "mysql":
        return _index(sql, name, table, columns)

    def create(rows: Sequence[Row]) -> Effect[object, SqlError]:
        if rows:
            return void
        return sql(
            "CREATE INDEX {} ON {} ({})",
            sql.identifier(name),
            sql.identifier(table),
            sql.unsafe(mysql_columns or columns),
        ).unprepared

    return sql(
        "SELECT 1 FROM information_schema.statistics "
        "WHERE table_schema = DATABASE() AND table_name = {} AND index_name = {}",
        table,
        name,
    ).flat_map(create)


def migrations(*, prefix: str = "cluster") -> migrator.Loader:
    """The message tables' migrations: ``0001`` to ``0003`` are Effect's,
    ``0004`` is pyfect's, and ``0005`` to ``0007`` are Effect's
    ``0004_mssql_lookup_indexes``, ``0005_retention_index`` and
    ``0006_address_index``, numbered after pyfect's. PostgreSQL DDL is serialized by the migrator;
    errors propagate (a retry in an aborted transaction cannot succeed).
    Deployed databases have run the earlier migrations: a change to the
    schema is a new one, never an edit of an old one."""
    messages_table = f"{prefix}_messages"
    replies_table = f"{prefix}_replies"

    def create_tables() -> Generator[Effect[Any, Any, Any], Any]:
        sql = (yield from SqlClient()).without_transforms()
        yield from _create_messages(sql, messages_table)
        yield from _index(
            sql,
            f"{messages_table}_shard_idx",
            messages_table,
            "shard_id, processed, last_read, deliver_at",
        )
        yield from _index(sql, f"{messages_table}_request_id_idx", messages_table, "request_id")
        yield from _create_replies(sql, replies_table)
        yield from _index(
            sql, f"{replies_table}_request_lookup_idx", replies_table, "request_id, kind, acked"
        )

    def entity_type_size() -> Generator[Effect[Any, Any, Any], Any]:
        sql = (yield from SqlClient()).without_transforms()
        messages = sql.identifier(messages_table)
        yield from sql.on_dialect_or_else(
            mssql=lambda: sql(
                "ALTER TABLE {} ALTER COLUMN entity_type VARCHAR(150) NOT NULL;", messages
            ),
            mysql=lambda: sql(
                "ALTER TABLE {} MODIFY entity_type VARCHAR(150) NOT NULL;", messages
            ).unprepared.ignore(log=False),
            pg=lambda: sql("ALTER TABLE {} ALTER COLUMN entity_type TYPE VARCHAR(150);", messages),
            or_else=lambda: void,
        )

    def pg_rowid_index() -> Generator[Effect[Any, Any, Any], Any]:
        sql = (yield from SqlClient()).without_transforms()
        yield from sql.on_dialect_or_else(
            pg=lambda: _index(sql, f"{messages_table}_rowid_idx", messages_table, "rowid"),
            or_else=lambda: void,
        )

    def exact_keys() -> Generator[Effect[Any, Any, Any], Any]:
        sql = (yield from SqlClient()).without_transforms()
        yield from sql.on_dialect_or_else(
            mysql=lambda: _exact_keys_mysql(sql, messages_table),
            mssql=lambda: _exact_keys_mssql(sql, messages_table),
            or_else=lambda: void,
        )

    def mssql_lookup_indexes() -> Generator[Effect[Any, Any, Any], Any]:
        # 0001 looked SQL Server's indexes up by name alone, so a same-named index on
        # another table skipped them. Writes force them, so create any missing.
        sql = (yield from SqlClient()).without_transforms()
        if sql.dialect != "mssql":
            return
        yield from _index(
            sql,
            f"{messages_table}_shard_idx",
            messages_table,
            "shard_id, processed, last_read, deliver_at",
        )
        yield from _index(sql, f"{messages_table}_request_id_idx", messages_table, "request_id")
        yield from _index(
            sql, f"{replies_table}_request_lookup_idx", replies_table, "request_id, kind, acked"
        )

    def retention_index() -> Generator[Effect[Any, Any, Any], Any]:
        sql = (yield from SqlClient()).without_transforms()
        # Serves delete_processed's lookup by entity type and final reply id.
        yield from _checked_index(
            sql,
            f"{messages_table}_retention_idx",
            messages_table,
            "entity_type, processed, last_reply_id",
        )

    def address_index() -> Generator[Effect[Any, Any, Any], Any]:
        # Serves requests_for_address and clear_address. On MySQL a prefix of
        # entity_id keeps the key short; lookups still compare the whole column.
        sql = (yield from SqlClient()).without_transforms()
        yield from _checked_index(
            sql,
            f"{messages_table}_address_idx",
            messages_table,
            "entity_type, entity_id, tag",
            "entity_type, entity_id(128), tag",
        )

    return migrator.from_record(
        {
            "0001_create_tables": gen(create_tables),
            "0002_entity_type_size": gen(entity_type_size),
            "0003_pg_messages_rowid_index": gen(pg_rowid_index),
            "0004_exact_keys": gen(exact_keys),
            "0005_mssql_lookup_indexes": gen(mssql_lookup_indexes),
            "0006_retention_index": gen(retention_index),
            "0007_address_index": gen(address_index),
        }
    )


def run_migrations(*, prefix: str = "cluster") -> Effect[None, Never, SqlClient]:
    """Run the message migrations; a failure is a defect."""
    return (
        migrator.make()(loader=migrations(prefix=prefix), table=f"{prefix}_migrations")
        .as_void()
        .or_die()
    )


def layer_migrations(*, prefix: str = "cluster") -> layer_.Layer[Never, Never, SqlClient]:
    return layer_.effect_discard(run_migrations(prefix=prefix))


def layer_storage(
    *, prefix: str = "cluster"
) -> layer_.Layer[MessageStorage, Never, SqlClient | ShardingConfig]:
    """Message storage on migrated tables (with its own snowflake
    generator)."""

    def storage(
        config: ShardingConfigService,
    ) -> Effect[MessageStorageService, Never, SqlClient | snowflake_.Generator]:
        return make_encoded_storage(
            prefix=prefix, shard_lock_expiration=config.shard_lock_expiration
        ).flat_map(make_encoded)

    return layer_.effect(MessageStorage, ShardingConfig().flat_map(storage)).pipe(
        layer_.provide(snowflake_.layer_generator)
    )


def layer_with(
    *, prefix: str = "cluster"
) -> layer_.Layer[MessageStorage, Never, SqlClient | ShardingConfig]:
    """``layer_storage`` after the migrations."""
    return layer_storage(prefix=prefix).pipe(layer_.provide(layer_migrations(prefix=prefix)))


layer: layer_.Layer[MessageStorage, Never, SqlClient | ShardingConfig] = layer_with()
"""``MessageStorage`` on the ``SqlClient`` in tables prefixed ``cluster``, after their
migrations (``layer_with()``)."""

__all__ = [
    "layer",
    "layer_migrations",
    "layer_storage",
    "layer_with",
    "make",
    "make_encoded_storage",
    "message_id_for_primary_key",
    "migrations",
    "run_migrations",
]


def _parse(text: str) -> Any:
    """A stored JSON column (written by ``_json_text.stringify``)."""
    return _json_text.parse(text)
