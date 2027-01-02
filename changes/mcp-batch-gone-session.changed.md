- `ai.mcp_server.layer_http` answers every batch that names an ended or unknown session with 404, as
  it does a single message. A batch with another problem, such as one for a revision without
  batches, got 400. On a 404, send a new `initialize`.
