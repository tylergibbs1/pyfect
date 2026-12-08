- `testing.TestTerminal`, Effect 4.2's `TestTerminal`: a `Terminal` that reads key presses a
  test scripts with `testing.input_text` and `testing.input_key` and records what is displayed
  (`testing.terminal_output`). Provide `TestTerminal.layer(columns=, rows=, open=)`. Input ends
  with the script, so a prompt that still needs input fails with `QuitError`; `open=True` keeps
  it open until `testing.end_input`
  ([Effect-TS/effect#11281](https://github.com/Effect-TS/effect/pull/11281)).
