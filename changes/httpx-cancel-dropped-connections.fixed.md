- `http.httpx_client`: interrupting a request while the client closes connections the server ended
  (or that expired) no longer leaves the others open, nor the request's own unused connection in
  the pool, where each took one of the pool's places for good.
