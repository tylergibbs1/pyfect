- `socket.server.make`, `make_unix`, `make_tls` and their layers wait for open connections to finish
  writing as the server closes, and drop those still open after `close_timeout` (500 ms by default)
  ([Effect-TS/effect#12416](https://github.com/Effect-TS/effect/pull/12416)). The server closed
  without waiting, and a peer that had stopped reading kept its connection for good. Set a longer
  `close_timeout` for peers on slow links.
