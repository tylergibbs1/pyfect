- `layer_schema_binary(max_frame_size=...)` limits what a client or server writes too, 16 MiB by
  default: a larger request or reply is a `MaxBufferSizeExceeded` defect of its call and is not
  sent ([Effect-TS/effect#11685](https://github.com/Effect-TS/effect/pull/11685)). Only the
  reader's limit counted before, so if you raised it on one side, raise it on the other as well.
  `layer_ndjson_with(max_buffer_size=...)` still limits only what a side reads. A SchemaBinary
  parser from `make_unsafe()` now raises `MaxBufferSizeExceeded` for such a frame, not
  `S.SchemaError`.
