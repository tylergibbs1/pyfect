- `sql.pg`: the error of a session that PostgreSQL ended for `idle_in_transaction_session_timeout`
  (`25P03`) is a retryable `ConnectionError`. It was an `UnknownError`, so a retry of retryable
  errors gave up on it
  ([Effect-TS/effect#12689](https://github.com/Effect-TS/effect/pull/12689)).
