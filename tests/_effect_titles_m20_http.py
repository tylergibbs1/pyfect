"""Effect 4.1.7 test titles not ported yet (milestone M20, the move from Effect 4.1.5):
HTTP, `HttpApi` and RPC.

Only this area's packages edit this file: each deletes the titles it ports.
``tests/_effect_title_omissions.py`` lists every title here as NOT_PORTED.
"""

from __future__ import annotations

TITLES: dict[str, tuple[str, ...]] = {
    "effect/test/http/HttpMiddleware.test.ts": ("sends access-control-max-age when maxAge is 0",),
    "effect/test/httpapi/HttpApiBuilder.test.ts": (
        "redacts Redacted path, query and header fields in server spans and route logs without listing them",  # noqa: E501
    ),
    "effect/test/httpapi/HttpApiClient.test.ts": (
        "fails closed when Redacted keys are renamed or a middleware rewrites the path prefix",
        "redacts Redacted params, query, headers and GET payload fields without listing them",
        "redacts Redacted path params in client error messages and JSON while keeping plain params visible",  # noqa: E501
    ),
    "effect/test/rpc/Rpc.test.ts": ("RpcGroup supports pipe on fresh and derived groups",),
    "platform/node/test/HttpApi.test.ts": (
        "declared error status with a non-JSON body fails with a StatusCodeError",
    ),
}
