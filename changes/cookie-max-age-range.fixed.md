- `http.cookies`: a cookie whose `Max-Age` ends after the last date there is, such as
  `Max-Age=9999999999999`, is kept and sent. The client's cookie jar took it for an expired one and
  deleted the stored cookie. A negative `Max-Age` too large for a float now deletes the cookie; it
  was ignored ([Effect-TS/effect#12319](https://github.com/Effect-TS/effect/pull/12319)).
