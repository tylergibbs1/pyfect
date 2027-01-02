- `ai.skill.from_files`, `ai.mcp_server.skill` and `ai.mcp_client`: a `SKILL.md` whose frontmatter
  holds more than 100,000 values is refused. About ten lines of YAML aliases that repeat each other
  could hang the reader and use all the memory, and an MCP server can send such a file to a client.
