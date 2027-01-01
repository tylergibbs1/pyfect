- `http.cookies`: an `Expires` without a time zone (`Wed Oct 21 07:28:00 2015`) is read as UTC, as
  browsers read it. It was read in the computer's own zone, so the cookie expired hours early or
  late. An `Expires` on a day that does not exist, such as `31 Feb`, is ignored; it was read as
  3 March ([Effect-TS/effect#12246](https://github.com/Effect-TS/effect/pull/12246)).
