- `ai.mcp_server.make()` needs a `Scope`, which holds the registrations built into the server. It
  needed nothing. Wrap the program in `fx.scoped(...)`, or provide `mcp_server.layer` instead.
