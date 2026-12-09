- `S.to_equivalence` compiles each schema node once and keeps the result on the node, so calling
  it again, or for another schema holding the same part, reuses it. Each call compiled every part
  again. An `override_to_equivalence` function now runs once per schema (Effect #10920).
