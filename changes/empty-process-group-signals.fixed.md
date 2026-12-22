- `process`: once a child has been reaped and its process group found empty, neither the group
  nor the child is signalled again, by `kill` or when the scope closes: their numeric ids can be
  another process's by then. The group is signalled (a failed leader's) or probed as soon as its
  leader is reaped
  ([Effect-TS/effect#11984](https://github.com/Effect-TS/effect/pull/11984)).
