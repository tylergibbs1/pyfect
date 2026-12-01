- MySQL: writes are no longer lost on servers where autocommit is off by default
  (`autocommit=0`). The client asks for autocommit on, but asyncmy skips `SET AUTOCOMMIT`
  when it thinks the server already has it on, and these servers say so in their greeting even
  when the new session has it off. **Affected:** apps using `pyfect.sql.mysql` on such a server
  with the default `autocommit`, or `autocommit=True`. There, plain and prepared writes outside
  a transaction returned success but were never committed, so they were lost when their
  connection closed. That includes writes after a `with_transaction`, whose own writes were
  committed. An `init_command` that only set the time zone didn't prevent it. Each new pooled
  connection now reads its session's autocommit from the server before its first statement, and
  sets it and reads it back if it has to. A connection that doesn't take the setting is closed
  and fails with a `ConnectionError`. `autocommit=False` and `None` mean what they did. An
  `init_command` that turns autocommit off still leaves it off on these servers, and where the
  default is on, the session still ends with it on. On these servers `init_command` now runs
  after autocommit is turned on, so its own writes commit one by one. With autocommit asked for
  on (the default), opening a connection takes one more round trip if it is already on, two with
  an `init_command`, and three if it has to be turned on. Statements take no more than before. Reproduced and fixed with asyncmy 0.2.18 on MySQL 9.7.4 and 8.4.13, each
  started with `--autocommit=0`; on 8.4.13 only a prepared `INSERT` with default settings was
  run. Other servers and versions weren't tested.
