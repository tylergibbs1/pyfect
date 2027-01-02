- `sql.pg`: each attempt to open a session has a `sql.connect` client span
  ([Effect-TS/effect#11266](https://github.com/Effect-TS/effect/pull/11266)), with the database, the
  server's address and port, and `error.type` (`timeout`, `refused`, `auth` or `other`) when it
  fails. A pool's attempts are root spans, and the `db.connect` span of a statement that waited for
  one links to it. Connects had no span of their own: if the new ones are noise, filter them by
  name.
