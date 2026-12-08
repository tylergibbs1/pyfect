- `yaml.parse` read `[a: 1]` as the string `"a: 1"`, `{a, b: 1}` as the key `"a, b"`,
  `{http://e: 2}` as the key `"http"` and `{a:b: c}` as the key `"a"`; these are now
  `[{"a": 1}]`, `{"a": None, "b": 1}`, `{"http://e": 2}` and `{"a:b": "c"}`, an empty key without
  a value (`{, a: 1}`) fails, and quoted pairs (`["a": 1]`) and keys without values (`{"a", b}`),
  which failed, are read, as in Effect 4.2.1 ([Effect-TS/effect@24e1b04](https://github.com/Effect-TS/effect/commit/24e1b04d00660d7b515cb36f6e1437517599cdc8)).
  JSON-like `{a:1}` is still `{"a": 1}` until 0.8.0.
