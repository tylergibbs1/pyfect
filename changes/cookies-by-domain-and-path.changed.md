- `http.cookies`: a `Cookies` holds one cookie per name, domain and path, in the order they were last
  set, as in Effect 4.2. It held one per name, so of two same-name cookies for different paths a
  response or `with_cookies_ref` lost the first, and a server could not expire a cookie for several
  domains or paths at once. `Cookies.cookies` is a tuple, not a mapping, and
  `Cookies(...)` takes an iterable of cookies: use `get(name)` for the cookie last set under a name
  and `from_record` for a mapping. `remove(name)` removes them all. To replace a cookie, set it with
  the same `domain` and `path`.
