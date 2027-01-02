- `sql.client`: the `begin` a driver gives `make` or `TransactionOptions` takes a third argument,
  `restore`, and `interruptible_begin=` is gone
  ([Effect-TS/effect#11615](https://github.com/Effect-TS/effect/pull/11615)). Where a driver passed
  `interruptible_begin=True`, wrap the effect `begin` returns in `restore(...)`; otherwise ignore
  the argument. Programs that only use the clients change nothing.
