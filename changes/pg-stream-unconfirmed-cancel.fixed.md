- A PostgreSQL stream ended before its statement now cancels the statement as an interrupted
  query does: once it has had 10 ms to finish on its own, pyfect sends the cancel and drains
  the stream itself, so it can tell whether PostgreSQL confirmed the cancel. An unconfirmed
  cancel retires a pooled session, and the held checkout's later statements fail with a
  `ConnectionError` instead of running where the late cancel could hit one. A confirmed cancel
  now keeps the session in the pool, where before every early end replaced it. Both follow
  Effect 4.2.1 ([#11300](https://github.com/Effect-TS/effect-smol/pull/11300)).
