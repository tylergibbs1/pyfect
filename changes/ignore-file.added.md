- `pyfect.ignore_file` (Effect 4.2's `IgnoreFile`): `gitignore(source, scope=...)` and
  `dockerignore(source)` parse `.gitignore` and `.dockerignore` text into a
  `path_filter.PathFilter` with Git's and BuildKit's semantics (Docker patterns Docker
  would read as regular expression syntax are an `Err` holding a `ParseError`)
  ([Effect-TS/effect@a366aea](https://github.com/Effect-TS/effect/commit/a366aeadc60c3d191d77f2ffea0c3f992e398259)).
