- `sql.client.make`: `is_transaction` may return the `SqlError` that ended the transaction, which
  its later statements then fail with, and `reject_ended_transactions=` is gone
  ([Effect-TS/effect#11994](https://github.com/Effect-TS/effect/pull/11994)). A driver that passed
  `reject_ended_transactions=False` returns its error there in place of `False`. With `sql.mysql`,
  the statements after one whose connection had to be closed to stop it fail with "the transaction
  has already ended" instead of an error of the closed connection.
