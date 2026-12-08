- `PgConnection.batch([pg.BatchStatement(sql, params), ...])` sends the statements unnamed in one
  pipeline closed by a single `Sync`, so PostgreSQL runs them as one transaction outside an open
  one; the PostgreSQL client uses it for `SqlClientService.batch`, as Effect 4.2's
  `PgConnection.batch`. An anonymous record in a batch's results comes back as text.
