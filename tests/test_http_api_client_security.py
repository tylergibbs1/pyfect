"""pyfect-specific checks of ``client.security_encode`` and ``layer_client_security``: a
scheme name the middleware does not declare fails when the layer is made."""

import pytest

from pyfect import effect, redacted
from pyfect.http import request as client_request
from pyfect.http_api import client, security
from pyfect.http_api.middleware import HttpApiMiddleware, layer_client_security


class Auth(HttpApiMiddleware, key="Test/Auth", security={"bearer": security.bearer}):
    pass


class Plain(HttpApiMiddleware, key="Test/Plain"):
    pass


def test_an_undeclared_scheme_name_fails_when_the_layer_is_made() -> None:
    with pytest.raises(ValueError, match="declares no security 'basic'"):
        layer_client_security(Auth, "basic", effect.succeed(redacted.make("x")))
    with pytest.raises(ValueError, match="it declares none"):
        layer_client_security(Plain, "bearer", effect.succeed(redacted.make("x")))


def test_security_encode_sets_each_scheme() -> None:
    request = client_request.get("http://localhost/")
    secret = redacted.make("a b;c")
    assert client.security_encode(request, security.bearer, secret).headers["authorization"] == (
        "Bearer a b;c"
    )
    assert client.security_encode(request, security.api_key(key="x-key"), secret).headers[
        "x-key"
    ] == ("a b;c")
    query = client.security_encode(request, security.api_key(key="k", in_="query"), secret)
    assert query.url_params.get_first("k") == "a b;c"
    cookie = client.security_encode(request, security.api_key(key="s", in_="cookie"), secret)
    assert cookie.headers["cookie"] == "s=a%20b%3Bc"
    basic = client.security_encode(
        request, security.basic, security.Credentials("u", redacted.make("p"))
    )
    assert basic.headers["authorization"] == "Basic dTpw"
