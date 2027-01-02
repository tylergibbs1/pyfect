"""Endpoint paths: the router path of an endpoint and the URL a client
builds from its path parameters (Effect's ``internal/path``)."""

from __future__ import annotations

import re
from collections.abc import Callable
from collections.abc import Set as AbstractSet

from pyfect.http._redacted_path import compile_template
from pyfect.http.find_my_way._paths import closing_parenthesis
from pyfect.schema import Top, ast

_EMPTY: frozenset[str] = frozenset()
_PARAM = re.compile(r":(\w+)", re.ASCII)
_PARAMS = re.compile(r"::|:(\w+)", re.ASCII)
_ENDS_NAME = ("", "/", "?", "(", ".", ":", "-")
"""What may follow a parameter's name in the path."""


def param_names(schema: Top | None) -> AbstractSet[str] | None:
    """The keys of a params struct; ``None`` when the schema is not a plain
    struct (any parameter may be one)."""
    if schema is None:
        return _EMPTY
    node = ast.encoded_objects(schema.__codec__().ast)
    if node is not None and not node.index_signatures:
        return frozenset(str(p.name) for p in node.properties)
    return None


def assert_path_params(identifier: str, method: str, path: str, schema: Top | None) -> None:
    """Raise ``ValueError`` when a closed ``schema`` lacks a parameter that starts a segment
    of ``path``: ``to_router_path`` would make it literal text. One inside a segment
    (``/offers:resolve``) may be meant as text."""
    names = None if schema is None else param_names(schema)
    if names is None:
        return
    missing: dict[str, None] = {}
    position = 0
    while (param := _PARAMS.search(path, position)) is not None:
        position = param.end()
        name = param.group(1)
        if name is None:
            continue
        following = path[position : position + 1]
        if name not in names:
            leading = path[: param.start()].endswith("/") or param.start() == 0
            if not leading or following not in _ENDS_NAME:
                continue
            missing[name] = None
        if following == "(":
            position = closing_parenthesis(path, position) + 1
    if missing:
        listed = ", ".join(f'":{name}"' for name in missing)
        raise ValueError(
            f'HttpApiEndpoint "{identifier}" ({method} {path}): missing path '
            f"parameter{'s' if len(missing) > 1 else ''} {listed} in params schema"
        )


def to_router_path(path: str, schema: Top | None) -> str:
    """``path`` with the parameters ``schema`` does not declare escaped
    (``::``), so they match literally."""
    if schema is None or ":" not in path:
        return path
    names = param_names(schema)
    if names is None:
        return path
    out: list[str] = []
    i = 0
    while i < len(path):
        char = path[i]
        if char != ":":
            out.append(char)
            i += 1
            continue
        if path[i + 1 : i + 2] == ":":
            out.append("::")
            i += 2
            continue
        param = _PARAM.match(path, i)
        if param is not None and param.group(1) in names:
            out.append(param.group(0))
            i = param.end()
            following = path[i : i + 1]
            if following == "(":
                end = closing_parenthesis(path, i)
                out.append(path[i : end + 1])
                i = end + 1
            elif following and following not in "/.-?":
                # find-my-way needs a regex to end the parameter name here. It
                # cannot cross ``following``: Effect's ``(.*?)``, next to another
                # lazy group, backtracks in time polynomial in the segment.
                out.append(f"([^{re.escape(following)}\\n]*?)")
        else:
            out.append("::")
            i += 1
    return "".join(out)


def all_params(path: str) -> tuple[str, ...]:
    """Every parameter ``path`` may have, by the name the router gives it and the one the
    client does: they differ for one with other characters next to it (``/:id$1``)."""
    routed = (part.name for part in compile_template(path, ()) if not isinstance(part, str))
    return (*routed, *(name for name in _PARAMS.findall(path) if name))


def replace_params(
    path: str,
    names: AbstractSet[str] | None,
    replace: Callable[[str, bool], str | None],
) -> str:
    """``path`` with each declared parameter replaced by ``replace(name,
    optional)``; ``None`` drops an optional parameter and its slash."""
    out: list[str] = []
    last = 0
    position = 0
    while (param := _PARAMS.search(path, position)) is not None:
        position = param.end()
        name = param.group(1)
        if name is None or (names is not None and name not in names):
            continue
        end = param.end()
        if path[end : end + 1] == "(":
            end = closing_parenthesis(path, end) + 1
        optional = path[end : end + 1] == "?"
        if optional:
            end += 1
        value = replace(name, optional)
        start = param.start()
        if value is None and path[start - 1 : start] == "/":
            start -= 1
        out.append(path[last:start] + (value or ""))
        position = end
        last = end
    out.append(path[last:])
    return "".join(out)
