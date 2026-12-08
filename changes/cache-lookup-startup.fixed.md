- `Cache`: `get` and `refresh` no longer call the `lookup` function while holding the cache's
  lock, so a lookup that resumes a fiber which reads the cache cannot deadlock. A refresh of a
  missing key is published before its lookup starts, so a `get` made meanwhile joins it
  instead of looking up again, and an invalidation made then is not lost. A raising `lookup`
  fails every caller that joined it and keeps nothing
  ([Effect-TS/effect#11550](https://github.com/Effect-TS/effect/pull/11550)).
