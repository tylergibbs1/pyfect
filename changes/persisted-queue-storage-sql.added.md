- `persisted_queue.layer_migrations_sql` / `migrations_sql` run the SQL queue table's migrations
  apart from a store (with a schema owner's connection at deployment), and
  `make_storage_sql` / `layer_storage_sql` build the store without running them, so workers
  only need `SELECT`, `INSERT`, `UPDATE` and `DELETE` on the table (and `USAGE` on its sequence
  on PostgreSQL), as Effect 4.1.8's `layerMigrationsSql` and `layerStorageSql`.
