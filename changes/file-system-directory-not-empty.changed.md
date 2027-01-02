- `FileSystem`: a directory that has entries fails with the new reason `DirectoryNotEmpty`
  ([Effect-TS/effect#11075](https://github.com/Effect-TS/effect/pull/11075)). `remove` without
  `recursive` failed with `BadResource`, and other calls with `Unknown`. Match `DirectoryNotEmpty`
  instead, and add it to an exhaustive match on `SystemErrorTag`.
