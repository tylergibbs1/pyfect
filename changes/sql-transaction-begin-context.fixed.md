- `sql.client.make_with_transaction`: a service that a custom `begin` adds to its own fiber's
  context reaches the transaction's body, as in Effect; the body ran with only the services from
  before `begin`. The caller's services and the transaction's still win over what `begin` set
  ([Effect-TS/effect#10872](https://github.com/Effect-TS/effect/pull/10872)).
