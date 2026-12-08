- `SqlClientService.batch` runs statements in order on one connection and returns each one's
  rows as a tuple, compiled and renamed by the client that built it, under one span (named
  `BATCH <target>` for several); a driver's connection with `execute_batch` (the new
  `pyfect.sql.connection.BatchConnection`) runs them in one call, as Effect 4.2's
  `SqlClient.batch` ([a154d06](https://github.com/Effect-TS/effect/commit/a154d06b32fcfc062ca5baac9e0e0450acf40a78)).
