- `PgConnection.query_text_values` and `PgClientService.query_text_values` return a statement's
  columns and its values as PostgreSQL's text (`pg.TextResult`), skipping psycopg's loaders;
  the client's runs on the active transaction's session and is traced as a statement, as
  Effect 4.1.6's `queryTextValues`.
