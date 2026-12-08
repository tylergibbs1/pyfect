- `FileSystem.copy` copies a symbolic link with its target as written, so a relative link in a
  copied tree points into the copy; it was made absolute, pointing back at the source
  ([Effect-TS/effect#11011](https://github.com/Effect-TS/effect/pull/11011)).
