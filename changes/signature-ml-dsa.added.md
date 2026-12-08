- `signature.ml_dsa44`, `ml_dsa65` and `ml_dsa87`: ML-DSA (FIPS 204) signatures with an empty
  context, as Effect 4.2.1's `Signature.mlDsa44/65/87`. Keys are stored as the 32-byte seed and
  the raw public key, generated from `SecureRandom` and built with `signature.private_key` and
  `signature.public_key`. `key_format` reads and writes them as PKCS#8 and SPKI (not JWK),
  reducing a PKCS#8 key that holds both the seed and the expanded key to its seed. The host
  `web_crypto` runs `ML-DSA-44/65/87` on `cryptography`; a `cryptography` or backend without
  ML-DSA fails with an `Unsupported` reason
  ([Effect-TS/effect#11083](https://github.com/Effect-TS/effect/pull/11083)).
