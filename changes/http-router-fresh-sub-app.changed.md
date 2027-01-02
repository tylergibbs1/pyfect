- `http.router`: `to_http_effect`, `in_memory_client` and `serve` build their app with a router of its
  own, as Effect 4.2. Built inside another router's layer, or next to a `router.layer` built further
  out, they shared that router: a sub-app's routes were served by the outer app too, around a check
  in the handler that mounted it. To add routes to the outer app, give it their layer instead.
