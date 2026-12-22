- `cli.completions`: the bash and zsh scripts work for an executable that is not named like its root
  command. They registered a function named after the executable and defined one named after the
  command, so completing printed `command not found`. An autoloaded zsh script for an executable
  with a dash in its name (`my-tool`) also completes after the first request; it offered nothing
  from the second one on
  ([Effect-TS/effect#11599](https://github.com/Effect-TS/effect/pull/11599)).
