- `cluster`: SQL runner storage no longer combines functions like `pg_backend_pid()` with a subquery
  when it sets up and cleans up its PostgreSQL lock connection. PlanetScale's Neki is reported to
  reject that, so that runners using advisory locks fail to start there. The new statements do the
  same on PostgreSQL; they were not tested on Neki (Effect-TS/effect#12074).
