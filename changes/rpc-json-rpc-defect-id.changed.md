- A defect of the connection is written in JSON-RPC with `"id": null` and the code `-32603`,
  `Internal error` ([Effect-TS/effect#11543](https://github.com/Effect-TS/effect/pull/11543)). It had
  the id `-32603`, which a client could take for a request's, and the code `1`: match on
  `error._tag == "Defect"` or the new code.
