- `FileSystem.remove` removes an empty directory without `recursive=True`; it failed with
  `BadResource`. A directory with entries still fails with `BadResource` unless `recursive`
  ([Effect-TS/effect#11075](https://github.com/Effect-TS/effect/pull/11075)).
