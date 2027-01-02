- `FileSystem.glob(input, *, root)` reads one pattern as a path filter, as it does a list of them
  ([Effect-TS/effect#10274](https://github.com/Effect-TS/effect/pull/10274)). `exclude` and `dot`
  are gone: write `fs.glob(["**/*.py", "!.venv"])` for `exclude=(".venv",)`, and
  `path_filter.select("**/*.py", dot=True)` for `dot=True`. The root is never a result, `link/` no
  longer matches a link to a directory, and a pattern with a `..` segment dies: pass the directory
  above as `root`. A `FileSystemService` of your own takes `glob(input, *, root=None)`.
