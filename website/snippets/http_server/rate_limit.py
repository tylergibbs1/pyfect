import pyfect as fx
from pyfect import layer
from pyfect.http import middleware, router, server_response, uvicorn_server
from pyfect.http.client import HttpClient
from pyfect.http.server_response import HttpServerResponse
from pyfect.persistence import RateLimiter, RateLimiterError, rate_limiter


@fx.fn
def hello(routes: router.HttpRouterService):
    yield from routes.add("GET", "/hello", server_response.text("hello"))


@fx.fn
def make_limit():
    # Two requests a minute per client address; the key is the whole store key.
    limited = middleware.rate_limit(
        limiter=(yield from RateLimiter()),
        limit=2,
        window="1 minute",
        key=lambda request: f"hello:{request.remote_address}",
    )

    def limit(app: fx.Effect[HttpServerResponse, router.Unhandled]):
        # An unreachable store is a RateLimiterError; here it becomes a defect (a 500).
        return limited(app).pipe(fx.catch_tag(RateLimiterError, fx.die))

    return limit


App = (
    router.use(hello)
    .pipe(layer.provide_merge(router.middleware(make_limit(), global_=True)))
    .pipe(layer.provide(rate_limiter.layer.pipe(layer.provide(rate_limiter.layer_store_memory))))
)


@fx.fn
def requests():
    http = yield from HttpClient()
    for _ in range(3):
        res = yield from http.get("/hello")
        quota = [res.headers.get(h) for h in ("ratelimit-remaining", "retry-after")]
        print(res.status, quota)


served = router.serve(App, disable_logger=True, disable_listen_log=True)
fx.run_main(requests().pipe(fx.provide(served)).pipe(fx.provide(uvicorn_server.layer_test())))
