- `ai.mcp_server.layer_stdio(...).launch()` under `run_main` exits 0 when the input ends, as in
  Effect. It exited 130. A supervisor that expects 130 should expect 0.
