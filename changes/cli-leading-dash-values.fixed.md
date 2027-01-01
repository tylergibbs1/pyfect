- CLI: a value that starts with a dash and holds a space, such as `--text "- check"`, is read
  as that text. It was taken for a cluster of short flags, and the `h` in it printed the
  command's help. A mistyped word with one dash is one error,
  `Unrecognized flag: -verbose`, where `-verbose` printed the version for its `v`: a cluster is
  split only when all its flags are known, also by the PowerShell completions
  ([Effect-TS/effect#12152](https://github.com/Effect-TS/effect/pull/12152)).
