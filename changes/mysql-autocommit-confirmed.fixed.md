- MySQL: writes that returned success could be lost on servers where autocommit is off by
  default (`autocommit=0`). **Affected:** apps using `pyfect.sql.mysql` on such a server with
  the default `autocommit`, or `autocommit=True`. Plain and prepared writes outside a
  transaction were never committed, so they were lost when their connection closed. Writes
  inside a `with_transaction` were committed, but plain writes after it were lost. An
  `init_command` that only set the time zone didn't prevent the loss. The server's greeting
  says autocommit is on even when the new session has it off, so asyncmy skipped
  `SET AUTOCOMMIT`.
  - Unless `autocommit=None`, each new pooled connection now asks the server for its session's
    autocommit (`SELECT @@SESSION.autocommit`) before its first statement. If that has to
    change, it's set and read back. If the query fails or its answer isn't clearly 0 or 1, if a
    change doesn't take, or if one of these steps takes more than 5 seconds, the connection is
    closed and the statement fails. Two steps still have no limit of their own: `init_command`
    with its `COMMIT`, and a `SET` sent after `init_command`.
  - `autocommit=False` and `None` mean what they did. An `init_command` that turns autocommit
    off still leaves it off if the session started off, and still ends with it on if the
    session started on. If the session starts off, autocommit is now turned on before
    `init_command` runs. Each of its writes then commits by itself, and an earlier one stays
    even if a later statement fails or rolls back.
  - When autocommit is asked for on (the default), opening a connection takes one more round
    trip if it's already on, two with an `init_command`, and three if it has to be turned on.
    Statements take no more than before.
  - Tested with asyncmy 0.2.18 on MySQL 9.7.4, and on 8.4.13 with one prepared `INSERT`, each
    started with `--autocommit=0`. MySQL-compatible servers and proxies, and other MySQL
    versions, weren't tested.
