- `rpc`: `RpcClientError` has the `cause` its reason holds, also as `__cause__`, so a printed failure
  shows it. A worker whose script was missing printed `WorkerSpawnError: spawn failed` and nothing
  of why ([Effect-TS/effect#11934](https://github.com/Effect-TS/effect/pull/11934)).
