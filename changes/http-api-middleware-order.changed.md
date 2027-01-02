- `http_api`: a middleware attached again, to an endpoint and then to its group or API, moves to its
  last position, the outermost, and still runs once ([Effect-TS/effect#12737](https://github.com/Effect-TS/effect/pull/12737)).
  It kept its first position, so a middleware added between the two could miss the service it
  provides. To keep the old order, attach it once, where it should be.
