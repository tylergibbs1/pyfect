- `pyfect.path_filter` (Effect 4.2's `PathFilter`): an ordered list of exclusion and inclusion
  rules that decides which `/`-separated paths to keep without touching the file system.
  `make`, `select`, `from_input`, `exclude` / `include` (glob patterns or a `PathMatcher`,
  with a `scope` and a `barrier`, `inherit` or `self` subtree), `concat`, `restrict`, `match`
  and `excludes`
  ([Effect-TS/effect@a366aea](https://github.com/Effect-TS/effect/commit/a366aeadc60c3d191d77f2ffea0c3f992e398259)).
