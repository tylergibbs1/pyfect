- `rpc.client`: a socket client drops a connection whose server has stopped reading
  ([Effect-TS/effect#12202](https://github.com/Effect-TS/effect/pull/12202)). Once a large request had
  filled the connection, the client's own ping waited to be written and the ping timeout waited for
  the ping, so the connection was never declared silent and its calls hung. The time limit now runs
  while the ping is being written, so a request that takes longer than `ping_interval` plus
  `ping_timeout` (10 seconds by default) to send, to a server that sends nothing meanwhile, fails too:
  raise `ping_timeout` for a client that sends such requests.
