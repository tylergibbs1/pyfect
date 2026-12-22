"""Records what a storage does on the connections it reserves from a client, such as the SQL
runner storage's lock connection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pyfect as fx
from pyfect.latch import Latch
from pyfect.sql.client import SqlClientService
from pyfect.sql.connection import Connection


@dataclass(eq=False)
class LockConnections:
    """The connections reserved from ``observed`` clients, and the statements sent on them."""

    count: int = 0
    statements: list[str] = field(default_factory=list[str])
    sending: Latch = field(default_factory=lambda: Latch(open=True))
    """While closed, a statement waits here before it goes to the server: a test that lines
    operations up behind one closes it, as a server can answer before the next one begins."""

    def observed(self, sql: SqlClientService) -> SqlClientService:
        def reserved(connection: Connection) -> Connection:
            self.count += 1
            return _Observed(connection, self)

        fields = sql.fields()
        fields["reserve"] = sql.reserve.map(reserved)
        return SqlClientService(**fields)


class _Observed:
    def __init__(self, inner: Connection, seen: LockConnections) -> None:
        self._inner = inner
        self._seen = seen

    def _record(self, sql: str, effect: fx.Effect[Any, Any]) -> fx.Effect[Any, Any]:
        recorded = fx.sync(lambda: self._seen.statements.append(sql))
        return recorded.and_then(self._seen.sending.when_open(effect))

    def execute(self, sql: str, params: Any, transform: Any, /) -> Any:
        return self._record(sql, self._inner.execute(sql, params, transform))

    def execute_raw(self, sql: str, params: Any, /) -> Any:
        return self._record(sql, self._inner.execute_raw(sql, params))

    def execute_stream(self, sql: str, params: Any, transform: Any, /) -> Any:
        return self._inner.execute_stream(sql, params, transform)

    def execute_values(self, sql: str, params: Any, /) -> Any:
        return self._record(sql, self._inner.execute_values(sql, params))

    def execute_values_unprepared(self, sql: str, params: Any, /) -> Any:
        return self._record(sql, self._inner.execute_values_unprepared(sql, params))

    def execute_unprepared(self, sql: str, params: Any, transform: Any, /) -> Any:
        return self._record(sql, self._inner.execute_unprepared(sql, params, transform))
