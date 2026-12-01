- MCP client: `list_tools_with_cache_hint` gives the tools `list_tools` does, as a
  `ToolsWithCacheHint` with the server's 2026-07-28 cache hint for the whole list (from Effect
  #10945). The `ListCacheHint` has the lowest `ttl_ms` of the pages, and `cache_scope` is
  `"public"` only if every page is. It is `None` before 2026-07-28, or when the server does not
  advertise tools. The client still caches nothing.
