- `middleware.cors(max_age=0)` sends `access-control-max-age: 0` on a preflight (from Effect
  #10840). It sent no header, so browsers kept the answer for their default 5 seconds instead
  of not caching it. `None` still sends no header.
