- `http.live_server`, `http.hypercorn_server`, the ASGI servers and `socket.server.make_web_socket`
  drop a WebSocket peer that has not answered a close frame after 500 ms, as Effect does
  ([Effect-TS/effect#11697](https://github.com/Effect-TS/effect/pull/11697)). They waited 30 seconds,
  and `make_web_socket` 10. If clients on slow links need longer to take what was sent before the
  close, set `websocket_close_timeout="30 seconds"`, or `close_timeout=10` (seconds) on
  `make_web_socket`.
