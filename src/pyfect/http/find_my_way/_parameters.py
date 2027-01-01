"""The parameters of a route, read up to the end of their path segment."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pyfect.http.find_my_way._paths import closing_parenthesis, trim_regex_anchors


@dataclass(frozen=True, slots=True)
class Parameters:
    """What one parametric node matches: ``:id``, ``:hour(\\d+)h:minute``, ``:name.json``."""

    names: tuple[str, ...]
    regex: re.Pattern[str] | None
    static_suffix: str
    pattern: str
    """What the route's pattern holds in place of their names and regexes."""
    end: int


def read_parameters(route: str, start: int, *, escape: bool) -> Parameters:
    """The parameters whose first name begins at ``start``, after its ``:``. ``escape``:
    lookups see a literal ``%`` as ``%25``."""
    names: list[str] = []
    regexps: list[str] = []
    parts = ""
    is_regex = False
    is_param_safe = True
    backtrack = ""
    name_start = j = start
    while True:
        c = route[j : j + 1]
        is_regex_param = c == "("
        is_static_part = c in ("-", ".")
        is_end = c == "/" or j == len(route)
        if not (is_regex_param or is_static_part or is_end):
            j += 1
            continue
        names.append(route[name_start:j])
        is_regex = is_regex or is_regex_param or is_static_part
        if is_regex_param:
            end = closing_parenthesis(route, j)
            regexps.append(trim_regex_anchors(route[j : end + 1]))
            j = end + 1
        else:
            regexps.append("(.*?)" if is_param_safe else f"({backtrack}|(?:(?!{backtrack}).)*)")
        is_param_safe = is_regex_param
        static_end = _static_end(route, j)
        static = route[j:static_end].replace("::", ":")
        if escape:
            static = static.replace("%", "%25")
        if static:
            backtrack = re.escape(static)
            regexps.append(backtrack)
        j = static_end
        parts += "()" + static
        if is_end or route[j : j + 1] == "/" or j == len(route):
            return Parameters(
                tuple(names),
                re.compile("(?:" + "".join(regexps) + r")\Z", re.ASCII) if is_regex else None,
                static,
                parts if is_regex else static,
                j,
            )
        j += 1
        name_start = j


def _static_end(route: str, start: int) -> int:
    """Where the literal text from ``start`` ends: at a ``/`` or the next parameter's ``:``
    (``::`` is a literal colon)."""
    j = start
    while j < len(route) and route[j] != "/":
        if route[j] == ":":
            if route[j + 1 : j + 2] != ":":
                break
            j += 1
        j += 1
    return j
