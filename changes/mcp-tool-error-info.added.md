- `ai.mcp_server` classifies the tool error results it makes in
  `_meta[mcp_schema.TOOL_ERROR_META_KEY]` (`"website.effect/toolError"`), which
  `mcp_schema.TOOL_ERROR_INFO` decodes: `{"kind": "failure"}` for a declared toolkit failure,
  with its nonempty `_tag` (an attribute, or a mapping's key) as `tag`; `{"kind":
  "invalidInput"}` for arguments that do not decode or a handler's `InvalidParams` (from
  2025-11-25, where these are results); `{"kind": "internal"}` otherwise. Results a handler
  marks `isError` itself are not classified
  ([6c6ea9f](https://github.com/Effect-TS/effect/commit/6c6ea9f41ad4f6e57ba2709743cfe142e2f65ad4)).
