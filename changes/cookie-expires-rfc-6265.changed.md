- `http.cookies.from_set_cookie` reads `Expires` by RFC 6265 section 5.1.1, as browsers do
  ([Effect-TS/effect#12246](https://github.com/Effect-TS/effect/pull/12246)): a time zone in it is
  ignored, and a date in another form, such as `2015-10-21T07:28:00Z`, is dropped, so that cookie
  lasts for the session. A server that sends such dates should send `Max-Age`, or `Expires` as
  `Wed, 21 Oct 2015 07:28:00 GMT`.
