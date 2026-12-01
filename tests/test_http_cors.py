"""pyfect-specific CORS behaviour: configurations browsers reject fail
when the middleware is built."""

import asyncio

import pytest

from pyfect import effect
from pyfect.http import server_response
from pyfect.http.middleware import cors
from pyfect.http.web import WebRequest
from pyfect.http.web_handler import to_web_handler


def test_credentials_with_every_origin_allowed_is_refused_when_built():
    # "Access-Control-Allow-Origin: *" with credentials is refused by browsers.
    with pytest.raises(ValueError, match="allowed_origins"):
        cors(credentials=True)


def test_credentials_with_listed_or_tested_origins_are_allowed():
    cors(credentials=True, allowed_origins=["https://a.example"])
    cors(credentials=True, allowed_origins=lambda origin: origin.endswith(".example"))


@pytest.mark.parametrize("origins", [["*"], ["https://a.example", "*"]])
def test_credentials_with_a_listed_wildcard_are_refused_when_built(origins: list[str]):
    with pytest.raises(ValueError, match="allowed_origins"):
        cors(credentials=True, allowed_origins=origins)


def test_a_preflight_sends_no_max_age_when_none_is_given():
    # 0 is a value (Effect's "sends access-control-max-age when maxAge is 0"); None is none.
    handler = to_web_handler(cors(max_age=None)(effect.succeed(server_response.empty())))
    request = WebRequest(
        "http://localhost/", method="OPTIONS", headers={"Origin": "https://client.example"}
    )

    async def main() -> str | None:
        return (await handler(request)).get("access-control-max-age")

    assert asyncio.run(main()) is None
