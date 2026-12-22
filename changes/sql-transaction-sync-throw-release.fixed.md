- `sql`: a transaction gives its connection back when the driver's `begin` raises instead of
  returning an effect. The connection stayed out of the pool for good, so a few such transactions
  left every later one waiting
  ([Effect-TS/effect#12053](https://github.com/Effect-TS/effect/pull/12053)).
