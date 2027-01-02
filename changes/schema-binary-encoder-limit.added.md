- `schema_binary.encoder`, `encode_unknown_sync` and `encode_many_unknown_sync` take
  `max_frame_size`, and raise a `SchemaError` for a frame that a `parser` with that limit would
  reject.
