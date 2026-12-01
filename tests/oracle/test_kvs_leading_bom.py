"""(pyfect) A string value reads back whole on the stores Effect's shared suite
(``_kv_suite``) doesn't run on here, and bytes already stored by the two stores that decode
their values read as before, but for a leading U+FEFF (Effect #10898). D1 can't hold a
``layer_sql`` store: its HTTP API binds no bytes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import pyfect as fx
from pyfect import file_system, path
from pyfect.persistence import key_value_store as kvs
from pyfect.sql import SqlClient, libsql, sqlite

from . import _kv_suite as suite

_PLATFORM = fx.layer.merge(file_system.layer, path.layer)

type Store = fx.Layer[kvs.KeyValueStore, Any, Any]


def _memory(_request: pytest.FixtureRequest) -> Store:
    return kvs.layer_memory


def _storage(_request: pytest.FixtureRequest) -> Store:
    return kvs.layer_storage(dict[str, str])


def _file_system(request: pytest.FixtureRequest) -> Store:
    directory: Path = request.getfixturevalue("tmp_path")
    return kvs.layer_file_system(str(directory)).pipe(fx.provide(_PLATFORM))


def _libsql(request: pytest.FixtureRequest) -> Store:
    server = request.getfixturevalue("libsql_server")
    client = libsql.layer(libsql.LibsqlClientConfig(url=server.url))
    return kvs.layer_sql(table="kvs_leading_bom").pipe(fx.provide(client))


STORES: dict[str, Callable[[pytest.FixtureRequest], Store]] = {
    "memory": _memory,
    "storage": _storage,
    "file-system": _file_system,
    "libsql": _libsql,
}


@pytest.mark.parametrize("store", list(STORES))
def test_string_values_round_trip(request: pytest.FixtureRequest, store: str) -> None:
    layer = STORES[store](request)
    # ``layer_storage`` holds only text, so only its ``get`` is compared.
    suite.run(layer, _text_round_trip if store == "storage" else suite.utf8_string_values)


def _text_round_trip():
    kv = yield from kvs.KeyValueStore()
    yield from kv.set("utf8", "\ufeffhéllo 👋")
    assert (yield from kv.get("utf8")) == "\ufeffhéllo 👋"


_BOM = b"\xef\xbb\xbf"
_STORED = {
    "empty": (b"", ""),
    "ascii": (b"hello", "hello"),
    "wide": ("héllo 👋".encode(), "héllo 👋"),
    "line-endings": (b"a\r\nb\rc\n", "a\r\nb\rc\n"),
    "inner-feff": (b"a" + _BOM + b"b", "a\ufeffb"),
    "invalid": (b"a\xffb\xe2\x82", "a\ufffdb\ufffd"),
    "part-of-a-feff": (b"\xef\xbb", "\ufffd"),
    "only-feff": (_BOM, "\ufeff"),
    "two-feffs": (_BOM * 2 + b"a", "\ufeff\ufeffa"),
}
"""Stored bytes and the text they read as. Only the last two read differently before."""

_CASES = pytest.mark.parametrize(("data", "text"), _STORED.values(), ids=_STORED)


@_CASES
def test_the_file_store_reads_stored_bytes(tmp_path: Path, data: bytes, text: str) -> None:
    (tmp_path / "key").write_bytes(data)

    def body():
        kv = yield from kvs.KeyValueStore()
        assert (yield from kv.get("key")) == text
        assert (yield from kv.get_bytes("key")) == data

    suite.run(kvs.layer_file_system(str(tmp_path)).pipe(fx.provide(_PLATFORM)), body)


@_CASES
def test_the_sql_store_reads_stored_bytes(tmp_path: Path, data: bytes, text: str) -> None:
    client = sqlite.layer(sqlite.SqliteClientConfig(filename=str(tmp_path / "test.db")))

    def body():
        kv = yield from kvs.KeyValueStore()
        sql = yield from SqlClient()
        row = {"id": "key", "value": data, "value_type": 0}
        yield from sql("INSERT INTO effect_key_value_store {}", sql.insert(row))
        assert (yield from kv.get("key")) == text
        assert (yield from kv.get_bytes("key")) == data

    suite.run(kvs.layer_sql().pipe(fx.layer.provide_merge(client)), body)
