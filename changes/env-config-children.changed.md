- Config from the environment: `MY_APP_HOST` makes `["MY_APP"]` a record whatever else is set, as in
  Effect ([Effect-TS/effect#12203](https://github.com/Effect-TS/effect/pull/12203)). Before, such a
  record was set aside for a value of `MY_APP` itself, for the string of `config.dict_of`, for an
  optional key or a default whose schema read nothing of it, and for a node of an `or_else`
  provider. So with `FEATURE_FLAGS_URL` set, `config.dict_of(S.String, "FEATURE_FLAGS")` is
  `{"URL": ...}`, and an optional `DATABASE_URL` fails when only `DATABASE_URL_REPLICA` is set.
  Rename the longer variable, or read it under another name.
