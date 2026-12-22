- `ai.mcp_server`: a request always gets an answer with its own id, or an `Invalid Request` error
  (-32600) with a null one. A numeric id that a float rounds to another whole number
  (`4503599627370496.5`, `1e-400`) was answered with that number. Over HTTP a request with a null id
  and a `result` member, or with the id `1e400`, got an empty 202. In a 2025-03-26 batch an entry
  that was no object was dropped, so `[1, 2]` was never answered; each now has its error in the
  batch's response. Ids such as `1.5` are accepted as before
  ([Effect-TS/effect#11991](https://github.com/Effect-TS/effect/pull/11991)).
