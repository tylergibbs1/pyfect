- PostgreSQL's `idle_in_transaction_session_timeout` ends a transaction that goes idle right after
  a `sql.batch`. The client could send PostgreSQL one more message after the batch, which turned the
  timeout off until the next statement.
