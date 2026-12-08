- `schema.aot_compiler`: installing a generated module keeps a dependency's entry that is
  already compiled (by another module, the JIT compiler or `compiler.set`) and replaces only the
  entries of the targets that request an operation, as Effect 4.2 does; a target without
  operations installs nothing. A compiled struct decoder reads every property through its
  entry under `errors="all"`, an `on_excess_property` or a concurrency other than 1, as
  Effect's does ([Effect-TS/effect#11201](https://github.com/Effect-TS/effect/pull/11201)).
