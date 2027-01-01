- `SchemaBinary`: a union whose members look alike when encoded (two structs with the same
  `Literal` tag, or a struct next to `S.Unknown`) now writes a value as the member the schema chose.
  The writer took the first member with a matching shape, so a valid value of a later one failed to
  encode ("Expected a number"), could not be read back, or lost the keys the first member does not
  have. Frames already written read as before
  ([Effect-TS/effect#11314](https://github.com/Effect-TS/effect/pull/11314)).
