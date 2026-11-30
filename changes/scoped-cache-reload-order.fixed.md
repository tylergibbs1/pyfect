- `ScopedCache.get` makes an expired entry it reloads the most recently used, as `Cache.get`
  already did, so it is no longer the next one evicted at capacity (Effect #10899).
