- A `SKILL.md` whose frontmatter is not valid YAML fails with the reason and its line, such as
  `quote text that starts with '>' at line 3`, in `skill.from_files`, `mcp_server.register_skill`
  and the MCP client's `read_skill_resource`. They said only that the frontmatter was missing or
  differed. Frontmatter is read by the stricter `yaml.parse`, so `description: > Use when refunding`
  now needs quotes. Frontmatter whose YAML aliases repeat each other into more than 100,000 values
  fails too, where reading it could hang.
