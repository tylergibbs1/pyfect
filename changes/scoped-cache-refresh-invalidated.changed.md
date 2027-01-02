- `ScopedCache.refresh` no longer caches a key that was invalidated while the refresh ran
  (`invalidate`, `invalidate_when` or `invalidate_all`), as `Cache.refresh` and Effect's do
  (Effect-TS/effect@ed5ff1d2d1): the caller gets the new value, its resources are released, and the
  next `get` looks the key up again. Before, the value came back into the cache. A refresh whose
  key was only evicted still caches it. To keep the refreshed resource, don't invalidate its key
  while it is refreshed, or `get` the key afterwards.
