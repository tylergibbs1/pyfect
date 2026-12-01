- `catch_reasons(Error, or_else=f)` type-checks with no cases (from Effect #10802): `f` handles
  every reason. It already ran, but pyright rejected the call. An `f` that fails with its
  reason types like `unwrap_reason(Error)`.
