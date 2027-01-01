- `McpServer`: a client that stopped reading no longer makes the server hold one fiber per
  notification it missed. Changes to the same resource, or to the same list, merge while the client
  has yet to take them, over stdio, HTTP and RPC, and a resource it unsubscribed from is dropped
  ([Effect-TS/effect#12167](https://github.com/Effect-TS/effect/pull/12167)).
