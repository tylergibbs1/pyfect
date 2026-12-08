- `FileSystem.glob` takes a `path_filter.PathFilter`, a list of patterns (`!` excludes) or a
  list of rules as Effect 4.2 does: results are relative to `root` and never `root` itself,
  a directory is read only where a rule could keep something inside, rules see each entry's
  own type, and an invalid pattern makes the effect die. A string pattern keeps its meaning,
  with `exclude` and `dot`, until 0.8.0
  ([Effect-TS/effect@a366aea](https://github.com/Effect-TS/effect/commit/a366aeadc60c3d191d77f2ffea0c3f992e398259)).
