- `sql.pg`: a pool opens a session without a `sql.connect` span while only checkouts with tracing
  disabled wait for one ([Effect-TS/effect#11401](https://github.com/Effect-TS/effect/pull/11401)).
  Sessions opened at startup or to refill the pool follow the setting the pool was made with.
