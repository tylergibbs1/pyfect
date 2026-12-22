- `config_provider.from_dot_env` with `expand_variables` keeps a `}` that follows an unbraced
  reference: `{"port":$PORT}` lost its closing brace, as if the reference were `${PORT}`
  ([Effect-TS/effect#11598](https://github.com/Effect-TS/effect/pull/11598)).
