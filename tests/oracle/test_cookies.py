"""Ports of Effect's ``http/Cookies.test.ts``.

Each test's docstring is the Effect test title. Cookie options are keyword
arguments; ``get`` / ``get_value`` give ``None`` for a missing cookie; the
cookie operations are ``Cookies`` methods.

Omitted, with the reason:

- ``identifies cookies errors``: ``isinstance(e, CookiesError)`` is the
  guard; a plain object with a ``_tag`` cannot pass for one.
"""

from datetime import UTC, datetime

import pytest

from pyfect import schema as S
from pyfect.http import cookies as c
from pyfect.http import schema as HS
from pyfect.result import Err, Ok


def test_rejects_delimiters() -> None:
    """rejects cookie attribute delimiters in names, domains, and paths"""
    assert c.make_cookie("a; Domain=evil.com; b", "token") == Err(
        c.CookiesError.from_reason("InvalidCookieName")
    )
    assert c.make_cookie("session", "token", domain="legit.com; Domain=.parent.tld") == Err(
        c.CookiesError.from_reason("InvalidCookieDomain")
    )
    assert c.make_cookie("session", "token", path="/; HttpOnly") == Err(
        c.CookiesError.from_reason("InvalidCookiePath")
    )


def test_accepts_tokens() -> None:
    """accepts RFC 6265 token names and legitimate domains and paths"""
    for domain in ("sub.example.com", ".sub.example.com"):
        cookie = c.make_cookie_unsafe(
            "!#$%&'*+-.^_`|~", "token", domain=domain, path="/some-path_with~chars/%20"
        )
        assert c.serialize_cookie(cookie) == (
            f"!#$%&'*+-.^_`|~=token; Domain={domain}; Path=/some-path_with~chars/%20"
        )


def test_from_set_cookie_ignores_invalid_names() -> None:
    """trims cookie pairs and ignores invalid cookie names"""
    cookies = c.from_set_cookie(["bad name=value", "session\t=\tabc", "encoded = %20abc%20"])
    assert cookies.get("bad name") is None
    assert cookies.get_value("session") == "abc"
    assert cookies.get_value("encoded") == " abc "


def test_ignores_invalid_max_age() -> None:
    """ignores invalid Max-Age attributes"""
    cookies = c.from_set_cookie(
        ["session=abc; Max-Age=0oops", "theme=dark; Max-Age=60; Max-Age=1.5"]
    )
    assert cookies.to_set_cookie_headers() == ["session=abc", "theme=dark; Max-Age=60"]


def test_expires_is_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    """parses Expires dates as UTC and ignores invalid ones"""
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    cookies = c.from_set_cookie(
        [
            "asctime=a; Expires=Wed Oct 21 07:28:00 2015",
            "zoneless=b; Expires=Wed, 21-Oct-15 07:28:00",
            "invalid=c; Expires=Sat, 31 Feb 2015 07:28:00 GMT",
            "leap=d; Expires=Mon, 29 Feb 2016 07:28:00 GMT",
        ]
    )
    assert cookies.to_set_cookie_headers() == [
        "asctime=a; Expires=Wed, 21 Oct 2015 07:28:00 GMT",
        "zoneless=b; Expires=Wed, 21 Oct 2015 07:28:00 GMT",
        "invalid=c",
        "leap=d; Expires=Mon, 29 Feb 2016 07:28:00 GMT",
    ]


def test_parse_header_unquotes_padded_values() -> None:
    """unquotes values surrounded by whitespace"""
    assert c.parse_header('a="1" ; b= "2"') == {"a": "1", "b": "2"}


_INVALID = c.Cookie(
    "session", "token", "token", c.CookieOptions(domain="legit.com; Domain=.evil.com")
)


def test_rejects_from_iterable() -> None:
    """rejects invalid cookies supplied through fromIterable"""
    with pytest.raises(c.CookiesError, match="InvalidCookieDomain"):
        c.from_iterable([_INVALID]).to_set_cookie_headers()


def test_rejects_set_cookie() -> None:
    """rejects invalid cookies supplied through setCookie"""
    with pytest.raises(c.CookiesError, match="InvalidCookieDomain"):
        c.EMPTY.set_cookie(_INVALID).to_set_cookie_headers()


_EXPIRED = c.from_record(
    {
        "session": c.make_cookie_unsafe(
            "session",
            "",
            path="/",
            secure=True,
            max_age=0,
            expires=datetime(1970, 1, 1, tzinfo=UTC),
        )
    }
)


def test_expire_cookie() -> None:
    """expireCookie returns a Result with an expired Set-Cookie value"""
    assert c.EMPTY.expire_cookie("session", path="/", secure=True) == Ok(_EXPIRED)
    assert _EXPIRED.to_set_cookie_headers() == [
        "session=; Max-Age=0; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Secure"
    ]


def test_expire_cookie_unsafe() -> None:
    """expireCookieUnsafe adds an expired Set-Cookie value"""
    assert c.EMPTY.expire_cookie_unsafe("session", path="/", secure=True) == _EXPIRED


def test_get_and_get_value() -> None:
    """get and getValue return Option"""
    cookies = c.from_set_cookie("session=abc; Path=/")
    assert cookies.get("session") is not None
    assert cookies.get_value("session") == "abc"
    assert cookies.get("missing") is None
    assert cookies.get_value("missing") is None
    assert c.EMPTY.get("constructor") is None


def test_schema_cookies_iso_round_trips_an_ordered_array_of_scoped_cookies() -> None:
    """serializerIso round trips an ordered array of scoped cookies"""
    iso = S.to_iso(HS.Cookies)
    values = (
        c.make_cookie_unsafe("session", "root", path="/"),
        c.make_cookie_unsafe("0", "zero"),
        c.make_cookie_unsafe("session", "api", path="/api"),
    )
    cookies = c.from_iterable(values)
    assert cookies.cookies == values
    assert iso.get(cookies) == values
    assert iso.set(values).to_set_cookie_headers() == [
        "session=root; Path=/",
        "0=zero",
        "session=api; Path=/api",
    ]


def test_schema_cookies_to_codec_json() -> None:
    """Schema.Cookies / toCodecJson"""
    cookies = c.from_set_cookie(
        [
            "sessionId=abc123; Path=/; HttpOnly; Secure",
            "sessionId=api; Path=/api",
            "language=en; Domain=.example.com; SameSite=Lax",
        ]
    )
    encoded = S.encode_sync(S.to_codec_json(S.to_type(HS.Cookies)))(cookies)
    assert encoded == (
        "sessionId=abc123; Path=/; HttpOnly; Secure",
        "sessionId=api; Path=/api",
        "language=en; Domain=example.com; SameSite=Lax",
    )


def test_record_from_cookies_converts_cookies_to_decoded_string_values() -> None:
    """RecordFromCookies converts cookies to decoded string values"""
    cookies = c.from_set_cookie(["session=abc", "theme=dark"])
    assert S.decode_sync(HS.RecordFromCookies)(cookies) == {"session": "abc", "theme": "dark"}
    encoded = S.encode_sync(HS.RecordFromCookies)({"session": "abc", "theme": "dark"})
    assert encoded.to_set_cookie_headers() == ["session=abc", "theme=dark"]


@pytest.mark.parametrize(
    ("value", "expires"),
    [
        ("Wed, 21-Oct-2015 07:28:00 GMT", datetime(2015, 10, 21, 7, 28, tzinfo=UTC)),
        ("Wed, 21 Oct 2015 07:28:00 -0500", datetime(2015, 10, 21, 7, 28, tzinfo=UTC)),
        ("Wed, 21 Oct 69 07:28:00 GMT", datetime(2069, 10, 21, 7, 28, tzinfo=UTC)),
        ("Wed, 21 Oct 70 07:28:00 GMT", datetime(1970, 10, 21, 7, 28, tzinfo=UTC)),
        ("7:8:9 october 1 2015", datetime(2015, 10, 1, 7, 8, 9, tzinfo=UTC)),
        ("Oct 21 2015", None),
        ("2015-10-21T07:28:00Z", None),
        ("10/21/2015 7:28 PM", None),
        ("Wed, 21 Oct 2015 24:00:00 GMT", None),
        ("Wed, 21 Oct 1600 07:28:00 GMT", None),
        ("nonsense", None),
    ],
)
def test_expires_takes_only_a_cookie_date(value: str, expires: datetime | None) -> None:
    """(pyfect) RFC 6265 section 5.1.1: a zone is ignored, and a date in another form is
    dropped."""
    cookie = c.from_set_cookie(f"a=1; Expires={value}").get("a")
    assert cookie is not None
    assert (cookie.options and cookie.options.expires) == expires


def test_keeps_same_name_cookies_with_a_different_domain_or_path() -> None:
    """keeps same-name cookies with a different domain or path, in the order they were last set"""
    cookies = c.from_set_cookie(
        [
            "session=a",
            "session=b; Domain=example.com",
            "session=c; Path=/",
            "session=d; Path=/API",
            "session=h; Path=/api",
            "0=zero",
            "Session=e",
            "session=f; Domain=.EXAMPLE.com",
            "session=g; Path=/",
        ]
    )
    assert cookies.to_set_cookie_headers() == [
        "session=a",
        "session=d; Path=/API",
        "session=h; Path=/api",
        "0=zero",
        "Session=e",
        "session=f; Domain=EXAMPLE.com",
        "session=g; Path=/",
    ]
    assert cookies.get("session") == c.make_cookie_unsafe("session", "g", path="/")
    assert cookies.get_value("session") == "g"
    assert cookies.to_record() == {"session": "g", "Session": "e", "0": "zero"}
    assert cookies.to_cookie_header() == "session=g; 0=zero; Session=e"
    assert cookies.remove("session").to_set_cookie_headers() == ["0=zero", "Session=e"]


def test_updates_replace_only_the_cookie_with_the_same_domain_and_path() -> None:
    """set, expireCookie and merge replace only the cookie with the same domain and path"""
    cookies = (
        c.EMPTY.set_unsafe("theme", "light", path="/")
        .expire_cookie_unsafe("session", path="/")
        .expire_cookie_unsafe("session", domain="example.com", path="/")
        .merge(c.from_set_cookie(["theme=blue; Path=/", "theme=red; Path=/docs"]))
    )
    assert cookies.to_set_cookie_headers() == [
        "session=; Max-Age=0; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
        "session=; Max-Age=0; Domain=example.com; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
        "theme=blue; Path=/",
        "theme=red; Path=/docs",
    ]


def test_set_all_replaces_by_domain_and_path_and_gives_the_first_error() -> None:
    """(pyfect) ``set_all`` follows the same identity as ``set``."""
    cookies = c.EMPTY.set_unsafe("a", "1", path="/")
    added = cookies.set_all([("a", "2", {"path": "/"}), ("a", "3")]).get_or_raise()
    assert added.to_set_cookie_headers() == ["a=2; Path=/", "a=3"]
    assert cookies.set_all([("b", "1"), ("b ad", "2")]) == Err(
        c.CookiesError.from_reason("InvalidCookieName")
    )
    assert cookies.to_json()["cookies"] == [cookie.to_json() for cookie in cookies]


# scoped storage: ``merge_into_array`` / ``to_request_cookie_header``

_NOW = 1_792_454_400_000.0  # Date.parse("2026-10-20T00:00:00Z")


def _merge(jar: tuple[c.Cookie, ...], url: str, set_cookie: str) -> tuple[c.Cookie, ...]:
    return c.merge_into_array(jar, url, c.from_set_cookie(set_cookie), _NOW)


def _header(jar: tuple[c.Cookie, ...], url: str) -> str | None:
    return c.to_request_cookie_header(jar, url, _NOW)


def test_isolates_host_only_cookies() -> None:
    """isolates host-only cookies without overwriting another host's session"""
    api = _merge((), "https://api.example.com/account", "session=secret")
    assert _header(api, "https://evil.example/hook") is None
    both = _merge(api, "https://evil.example/hook", "session=attacker")
    assert _header(both, "https://api.example.com/account") == "session=secret"
    assert _header(both, "https://evil.example/hook") == "session=attacker"
    assert _header(both, "https://sub.api.example.com/account") is None


def test_domain_cookies() -> None:
    """accepts matching Domain cookies but rejects foreign, single-label and IP domains"""
    jar = _merge((), "https://www.example.com/", "session=secret; Domain=example.com; Path=/")
    assert _header(jar, "https://api.example.com/") == "session=secret"
    assert _header(jar, "https://example.com/") == "session=secret"
    assert _header(jar, "https://notexample.com/") is None
    for url, domain in [
        ("https://evil.example/", "bank.example"),
        ("https://notexample.com/", "example.com"),
        ("https://www.example.com/", "com"),
        ("http://127.0.0.1/", "127.0.0.1"),
    ]:
        rejected = _merge((), url, f"session=secret; Domain={domain}")
        assert _header(rejected, url) is None
        assert _header(rejected, "https://bank.example/") is None


def test_normalizes_seeded_domains() -> None:
    """normalizes leading dots and case in seeded cookie domains"""
    seeded = (c.make_cookie_unsafe("session", "secret", domain=".EXAMPLE.com", path="/"),)
    merged = c.merge_into_array((), "https://api.example.com/", c.from_iterable(seeded), _NOW)
    for jar in (seeded, merged):
        assert [
            _header(jar, "https://example.com/"),
            _header(jar, "https://www.example.com/"),
            _header(jar, "https://notexample.com/"),
        ] == ["session=secret", "session=secret", None]


def test_default_path_and_segment_boundaries() -> None:
    """uses the response's default path and matches explicit paths on segment boundaries"""
    for cookie in ("session=secret", "session=secret; Path=/account"):
        jar = _merge((), "https://api.example.com/account/settings", cookie)
        assert _header(jar, "https://api.example.com/account") == "session=secret"
        assert _header(jar, "https://api.example.com/account/other") == "session=secret"
        assert _header(jar, "https://api.example.com/") is None
        assert _header(jar, "https://api.example.com/account2") is None


def test_host_only_replaces_domain_cookie() -> None:
    """replaces a Domain cookie with a host-only cookie of the same name and path"""
    domain = _merge((), "https://example.com/", "session=domain; Domain=example.com; Path=/")
    assert _header(domain, "https://sub.example.com/") == "session=domain"
    replaced = _merge(domain, "https://example.com/", "session=host; Path=/")
    assert _header(replaced, "https://example.com/") == "session=host"
    assert _header(replaced, "https://sub.example.com/") is None
    assert c.serialize_cookie(replaced[0]) == "session=host; Path=/"


def test_same_name_longest_path_first() -> None:
    """serializes same-name cookies longest path first"""
    root = _merge((), "https://example.com/", "session=root; Path=/")
    jar = _merge(root, "https://example.com/account", "session=account; Path=/account")
    assert _header(jar, "https://example.com/account/settings") == "session=account; session=root"


def test_secure_only_over_https() -> None:
    """sends Secure cookies only over HTTPS"""
    jar = _merge((), "https://api.example.com/", "session=secret; Secure")
    assert _header(jar, "https://api.example.com/") == "session=secret"
    assert _header(jar, "http://api.example.com/") is None


def test_deletes_every_scope_of_a_cookie_cleared_in_one_response() -> None:
    """deletes every scope of a cookie cleared in one response"""
    url = "https://www.example.com/"
    set_cookies = ["session=host; Path=/", "session=domain; Domain=example.com; Path=/"]
    jar = c.merge_into_array((), url, c.from_set_cookie(set_cookies), _NOW)
    assert _header(jar, url) == "session=host; session=domain"
    cleared = [
        "session=; Path=/; Max-Age=0",
        "session=; Domain=.example.com; Path=/; Expires=Thu, 01 Jan 1970 00:00:00 GMT",
    ]
    assert c.merge_into_array(jar, url, c.from_set_cookie(cleared), _NOW) == ()


def test_max_age_zero_deletes() -> None:
    """deletes cookies with Max-Age=0 and does not send expired cookies"""
    stored = _merge((), "https://api.example.com/", "session=secret; Path=/")
    assert _header(stored, "https://api.example.com/") == "session=secret"
    removed = _merge(stored, "https://api.example.com/", "session=; Path=/; Max-Age=0")
    expired = _merge(
        (), "https://api.example.com/", "session=secret; Expires=Mon, 01 Jan 2024 00:00:00 GMT"
    )
    assert removed == ()
    assert _header(removed, "https://api.example.com/") is None
    assert _header(expired, "https://api.example.com/") is None


@pytest.mark.parametrize("max_age", ["9999999999999", "9" * 400, "9" * 5000])
def test_max_age_past_every_date(max_age: str) -> None:
    """keeps or deletes cookies whose Max-Age is out of range for a Date"""
    url = "https://api.example.com/"
    cookies = c.from_set_cookie(f"session=1; Max-Age={max_age}")
    stored = c.merge_into_array((), url, cookies, _NOW)
    assert _header(stored, url) == "session=1"
    expired = c.from_set_cookie(f"session=2; Max-Age=-{max_age}")
    assert c.merge_into_array(stored, url, expired, _NOW) == ()


def test_resolves_default_paths_before_replacing() -> None:
    """resolves default paths before replacing cookies in last-set order"""
    url = "https://example.com/a/b"
    cookies = c.from_set_cookie(["session=1; Path=/a", "session=2", "session=3; Path=/a"])
    jar = c.merge_into_array((), url, cookies, _NOW)
    assert _header(jar, "https://example.com/a/x") == "session=3"

    with_expiry = c.merge_into_array(
        (),
        url,
        c.from_set_cookie(["session=1; Path=/a", "session=; Max-Age=0", "session=3; Path=/a"]),
        _NOW,
    )
    assert _header(with_expiry, "https://example.com/a/x") == "session=3"


def test_storage_edges_checked_under_node() -> None:
    """Not an Effect title: 4.1.2's edges, each checked under Node. ``Max-Age``
    is an optional ``-`` and digits (``+5`` is ignored, ``-0`` is ``0``); a
    quoted header value is trimmed inside its quotes; a seeded cookie whose
    domain is the tail of an IPv4 address does not reach that address; a
    cookie without a domain is never sent."""
    parsed = c.from_set_cookie(["a=1; Max-Age=+5", "b=2; Max-Age=-0", "c=3; Max-Age= 7 "])
    assert parsed.to_set_cookie_headers() == ["a=1", "b=2; Max-Age=0", "c=3; Max-Age=7"]
    assert c.parse_header('a=" 1 "; b="2') == {"a": "1", "b": ""}
    seeded = (c.make_cookie_unsafe("s", "x", domain="0.1"),)
    assert c.to_request_cookie_header(seeded, "http://10.0.0.1/", 0) is None
    assert (
        c.to_request_cookie_header((c.make_cookie_unsafe("s", "x"),), "http://a.test/", 0) is None
    )
