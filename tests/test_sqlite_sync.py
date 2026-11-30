"""SQLite files a test opens commit without fsync unless it is marked ``sqlite_fsync``
(tests/_sqlite_sync.py)."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest


def _sync(path: Path, *, autocommit: bool = True) -> object:
    with closing(sqlite3.connect(path, autocommit=autocommit)) as conn:
        return conn.execute("PRAGMA synchronous").fetchone()[0]


def test_a_file_opened_in_a_test_skips_fsync(tmp_path: Path):
    assert _sync(tmp_path / "a.db") == 0


@pytest.mark.sqlite_fsync
def test_a_marked_test_keeps_the_default_sync(tmp_path: Path):
    assert _sync(tmp_path / "a.db") == 2


def test_a_connection_that_opens_in_a_transaction_still_opens(tmp_path: Path):
    # PEP 249 mode begins at once, and SQLite refuses a sync change inside a transaction.
    assert _sync(tmp_path / "a.db", autocommit=False) == 2


def test_a_locked_database_still_opens(tmp_path: Path):
    """``sqlite3.connect`` reads nothing, so it opens a file another connection has locked;
    pyfect opens with ``timeout=0`` and sets its busy timeout after. Changing the sync reads
    the schema, which failed there at once and left the connection unclosed."""
    path = tmp_path / "a.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as holder:
        holder.execute("CREATE TABLE t (a)")
        holder.execute("BEGIN EXCLUSIVE")
        with closing(sqlite3.connect(path, timeout=0)) as conn:
            holder.execute("COMMIT")
            assert conn.execute("SELECT count(*) FROM t").fetchone() == (0,)


def test_a_file_that_is_not_a_database_opens_and_fails_at_its_first_statement(tmp_path: Path):
    path = tmp_path / "a.db"
    path.write_bytes(b"not a database" * 100)
    with (
        closing(sqlite3.connect(path)) as conn,
        pytest.raises(sqlite3.DatabaseError, match="not a database"),
    ):
        conn.execute("SELECT 1 FROM sqlite_master")
