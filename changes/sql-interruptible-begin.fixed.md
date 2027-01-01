- `sql.pg` and `sql.mysql`: interrupting `with_transaction`, or timing it out, ends a `BEGIN` the
  server has not answered. It waited for the answer, so `with_transaction(...).timeout("1 second")`
  on a stalled server never ended. The statement is now cancelled as any other is, which the server
  gets a few seconds to confirm, and the connection is rolled back or replaced. A MySQL connection
  whose `ROLLBACK` failed is closed; it went back to the pool with its transaction possibly still
  open ([Effect-TS/effect#11615](https://github.com/Effect-TS/effect/pull/11615)).
