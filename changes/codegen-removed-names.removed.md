- `schema.representation.to_code_document` and `make_code`, and `codegen.Module.add_schemas`'s
  `bindings=`, which warned since 0.6.36 and 0.7.0. Instead of `to_code_document(document)`, add
  the document's schemas to a `codegen.Module` (`module.add_schemas({...}, references=...)`) and
  `print()` it; write `Code(runtime, type)` for `make_code(runtime, type)`; and read the mapping
  `add_schemas` returns instead of passing `bindings=`.
