- `sql.migrator`: a migration with id 0 (`0000_init`) runs on a database with no migration
  recorded, on every dialect; it was skipped without an error. A database with a migration
  recorded still runs only the newer ones, so one already past id 0 never runs it, as in Effect
  ([Effect-TS/effect#10834](https://github.com/Effect-TS/effect/pull/10834)).
