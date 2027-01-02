- `ai.mcp_server` refuses a request whose numeric id is a fraction or past `2**53 - 1`, with error
  -32600 and a null id ([Effect-TS/effect#11991](https://github.com/Effect-TS/effect/pull/11991)).
  It answered with the id as sent. Use whole numbers up to `2**53 - 1`, or strings.
