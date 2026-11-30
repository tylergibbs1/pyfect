- `MssqlClientConfig.request_timeout`: a request (a statement, procedure call or transaction
  control) with no response packet in that time is cancelled on the server and fails with an
  `SqlError`. A statement or procedure call keeps its connection. A begin, commit, rollback or
  savepoint request may or may not have run, so its connection is closed and the pool replaces
  it; the whole transaction ends with it, and later requests in it fail. A commit that timed
  out may have committed. Effect's client reuses the connection, which may still be in the
  transaction. Unset, 0 or infinite means no timeout, as before. Effect's client times out
  after 15 seconds by default
  ([Effect-TS/effect#10866](https://github.com/Effect-TS/effect/pull/10866)).
