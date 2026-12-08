- A transaction the database ended itself, such as SQLite's after `INSERT OR ROLLBACK`, fails its
  later statements and savepoints with `SqlError` ("the transaction has already ended") instead of
  running them outside it, where they were kept, as in Effect 4.2. PostgreSQL keeps failing a dead
  session's statements with its own error until 0.8.0.
