- `process`: after `handle.unref`, neither a non-zero exit of the child nor the close of its scope
  signals its process group
  ([Effect-TS/effect#10931](https://github.com/Effect-TS/effect/pull/10931)). Both ended whatever
  the child had started. Call `handle.kill` to end the group.
