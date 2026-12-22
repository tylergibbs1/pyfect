- WebSocket servers drop a peer that does not answer the server's close frame. `live_server` waited
  for as long as the handler read, so a half-open connection kept its handler for good and held up
  shutdown for the whole `graceful_shutdown_timeout`, and a peer that had stopped reading kept its
  connection after the handler was done. `hypercorn_server` had the same hang and used
  `websocket_close_timeout` only after a too-large message; it now covers every close.
  `live_server` has the option too. Both wait 30 seconds by default; a shorter one lets a shutdown
  end sooner ([Effect-TS/effect#11697](https://github.com/Effect-TS/effect/pull/11697)).
