- Completion scripts offer the global flags a command accepts, and `--completions` the active
  `CliConfig` built-ins (`completions.from_command(command, built_ins=...)` takes them); each
  flag is offered only in the spellings the parser resolves to it there, so a local flag that
  takes a global flag's name or alias hides that spelling (`FlagDescriptor.short` marks a flag
  left with only its short alias)
  ([Effect-TS/effect#11548](https://github.com/Effect-TS/effect/pull/11548)).
