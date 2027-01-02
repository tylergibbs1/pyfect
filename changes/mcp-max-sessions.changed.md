- `ai.mcp_server.layer_http` keeps 10,000 sessions by default, and at `max_sessions` a new one ends
  the idle session unused for the longest, whose id then gets 404 and whose client starts another
  ([Effect-TS/effect#11310](https://github.com/Effect-TS/effect/pull/11310)). It kept 1,000, and an
  `initialize` past them got 503. `max_sessions="unbounded"` sets no limit. Pass `max_sessions=1000`
  to keep the old number.
