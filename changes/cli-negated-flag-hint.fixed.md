- CLI: the error for a negated flag given an inline value, such as `--no-open=true`, says to
  use `--no-open` by itself; it repeated the rejected `--no-open=true`
  ([Effect-TS/effect#12207](https://github.com/Effect-TS/effect/pull/12207)).
