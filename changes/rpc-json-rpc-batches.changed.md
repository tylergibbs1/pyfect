- `nd_json_rpc` writes the response to a batch as one array on one line, as JSON-RPC asks; it wrote a
  line for each request. Invalid entries of a batch are answered in that array, or in an array of
  their own when the batch has no requests, not one by one
  ([Effect-TS/effect#11563](https://github.com/Effect-TS/effect/pull/11563)). A client that reads the
  lines itself has to accept an array; pyfect's and Effect's clients do.
