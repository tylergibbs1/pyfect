- `toml.parse` reads TOML 1.1, as Effect 4.2's `Toml.parse`: inline tables may span lines and
  hold comments and a trailing comma, strings take the `\e` and `\xHH` escapes, and a time may
  leave out its seconds, which read as `:00` (`13:37` is `"13:37:00"`)
  ([Effect-TS/effect@5fea4eb](https://github.com/Effect-TS/effect/commit/5fea4eb75c1ecde3f0db6e92db5257abf025adea)).
