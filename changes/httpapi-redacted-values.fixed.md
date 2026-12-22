- `http_api`: a path param, query parameter, header or `GET` payload field whose schema holds a
  `Redacted` no longer shows in clear text in client and server spans (`url.full`, `url.path`,
  `url.query` and `http.request.header.*`), the request log, client and server error messages, or
  the URL and headers of a printed or logged request, response or error. Its name had to be listed
  in `RedactedNames` for that, and a path param showed in client spans and errors even then. The
  names now come from the schema; when it renames its keys, is a union or takes any key, every
  value of that part is hidden. What is sent and decoded is unchanged
  ([Effect-TS/effect#10850](https://github.com/Effect-TS/effect/pull/10850)).
