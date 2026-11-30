- Tests only: opening a SQLite file that another connection has locked works in a test as it
  does outside one. `tests/_sqlite_sync.py` set the sync inside `sqlite3.connect`, which reads
  the schema: with pyfect's `timeout=0` it failed at once and left the connection unclosed.
