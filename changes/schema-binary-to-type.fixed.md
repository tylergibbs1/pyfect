- `S.to_type(schema_binary.to_codec(schema))` checks values when encoding; it passed invalid
  ones through, trusting a binary layer the projection had removed, as Effect 4.2 fixed
  ([Effect-TS/effect#11291](https://github.com/Effect-TS/effect/pull/11291)).
