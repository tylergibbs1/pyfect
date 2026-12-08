- `yaml.parse` read a `---` line with content as text (`--- a` was the string `"--- a"`,
  `--- a: 1` the key `"--- a"`), text after `...` as content, and a `---` or `...` line inside a
  root block or quoted scalar as part of it. A marker at the start of a line now always ends the
  document, a block collection on a `---` line and anything but a comment after `...` fail, as in
  Effect 4.2.1 ([Effect-TS/effect@3fae6ad](https://github.com/Effect-TS/effect/commit/3fae6adab36436cc7f3ca8f57213b33a7c4387ff)).
