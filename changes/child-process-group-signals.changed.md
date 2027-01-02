- `process`: killing a child made with `detached=False`, or closing its scope, signals only that
  child ([Effect-TS/effect#10846](https://github.com/Effect-TS/effect/pull/10846)). If the child had
  made itself the leader of a process group, the whole group was signalled. Leave `detached` out to
  end what the child started as well.
