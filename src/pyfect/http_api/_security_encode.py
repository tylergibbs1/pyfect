"""Setting a credential on a client request where a security scheme declares it (Effect's
``HttpApiClient.securityEncode``)."""

from __future__ import annotations

from typing import overload
from urllib.parse import quote

from pyfect import redacted
from pyfect._js import text_encode, trim
from pyfect.http.request import HttpClientRequest
from pyfect.http_api.security import ApiKey, Basic, Credential, Credentials, Http, HttpApiSecurity
from pyfect.redacted import Redacted


@overload
def security_encode(
    request: HttpClientRequest, security: Basic, credential: Credentials
) -> HttpClientRequest: ...
@overload
def security_encode(
    request: HttpClientRequest, security: Http | ApiKey, credential: Redacted[str]
) -> HttpClientRequest: ...
def security_encode(
    request: HttpClientRequest, security: HttpApiSecurity, credential: Credential
) -> HttpClientRequest:
    """``request`` with ``credential`` where ``security`` declares it: ``Authorization:
    Basic ...`` for ``basic``, ``Authorization: <scheme> <token>`` for ``http`` and
    ``bearer``, and the named header, query parameter or cookie for ``api_key``. A cookie
    value is URI-encoded and replaces a cookie of the same name, keeping the others."""
    return encode_credential(request, security, credential)


def encode_credential(
    request: HttpClientRequest, security: HttpApiSecurity, credential: Credential
) -> HttpClientRequest:
    """``security_encode`` for a scheme and credential known only at runtime: raises
    ``TypeError`` when the credential is not the scheme's kind."""
    match security, credential:
        case Basic(), Credentials(username=username, password=password):
            return request.basic_auth(username, password)
        case Http(scheme=scheme), Redacted():
            return request.set_header("authorization", f"{scheme} {redacted.value(credential)}")
        case ApiKey(key=key, in_="header"), Redacted():
            return request.set_header(key, redacted.value(credential))
        case ApiKey(key=key, in_="query"), Redacted():
            return request.set_url_param(key, credential)
        case ApiKey(key=key), Redacted():
            value = quote(text_encode(redacted.value(credential)), safe="!'()*")
            return request.set_header(
                "cookie", _set_cookie(request.headers.get("cookie"), key, value)
            )
        case _:
            raise TypeError(f"security_encode: {credential!r} is not a credential for {security!r}")


def _set_cookie(header: str | None, name: str, value: str) -> str:
    pairs = [
        pair
        for part in (header or "").split(";")
        if (pair := trim(part)) != "" and trim(pair.split("=", 1)[0]) != name
    ]
    pairs.append(f"{name}={value}")
    return "; ".join(pairs)
