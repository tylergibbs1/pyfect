- `jose`: when the crypto backend itself fails, `JoseError.reason` is a `CryptoFailed` with the
  module and method, without the backend's message
  ([Effect-TS/effect#10922](https://github.com/Effect-TS/effect/pull/10922)). It was an
  `InvalidKey`, which now means only a key that the algorithm refuses. Add `CryptoFailed` to an
  exhaustive match on the reason.
