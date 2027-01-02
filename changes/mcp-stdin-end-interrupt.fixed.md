- `ai.mcp_server.run_stdio(on_stdin_end="interrupt")` returns when the input ends, so `run_main`
  exits 0. It ended as interrupted, so `run_main` exited 130.
