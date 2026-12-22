- `sql.pg`: a statement fails at once with PostgreSQL's own error, and its connection closes, when
  the server ends the session with `FATAL` or `PANIC` (a transaction timeout, a shutdown) but the
  socket stays open, as behind some proxies. It waited for the socket to close, so it hung; a
  `listen` on an idle session never heard that the session had ended
  ([Effect-TS/effect#11936](https://github.com/Effect-TS/effect/pull/11936)).
