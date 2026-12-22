"""A reply handler is registered before anything else its caller does.

``MessageStorage`` drops a reply saved while no handler is registered for its request. A
forked fiber starts only once the forking one gives up its turn, and a query that is over
before it is waited for takes no turn, so a handler forked without ``start_immediately`` can
miss a reply: a persisted stream whose first chunk it missed hung for good. So a function
that calls ``register_reply_handler`` starts each of its forks immediately.
"""

import ast
from collections.abc import Iterable, Iterator

import _source
from _source import SRC

_REGISTER = "register_reply_handler"
_FORKS = frozenset({"fork", "fork_scoped", "fork_in", "fork_daemon", "_fork"})
_Function = ast.FunctionDef | ast.AsyncFunctionDef


def _calls(node: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    for call in ast.walk(node):
        match call:
            case ast.Call(func=ast.Name(id=name) | ast.Attribute(attr=name)):
                yield name, call
            case _:
                pass


def _starts_immediately(call: ast.Call) -> bool:
    return any(
        keyword.arg == "start_immediately"
        and isinstance(keyword.value, ast.Constant)
        and keyword.value.value is True
        for keyword in call.keywords
    )


def _registering(nodes: Iterable[ast.AST]) -> list[_Function]:
    return [
        node
        for node in nodes
        if isinstance(node, _Function) and any(name == _REGISTER for name, _ in _calls(node))
    ]


def _late_forks(function: _Function) -> list[int]:
    return [
        call.lineno
        for name, call in _calls(function)
        if name in _FORKS and not _starts_immediately(call)
    ]


def test_every_reply_handler_is_registered_at_once() -> None:
    registering = [
        (path, function)
        for path in _source.files(SRC)
        if _source.mentions(path, _REGISTER)
        for function in _registering(_source.walk(path))
    ]
    assert {path.name for path, _ in registering} >= {"runner_server.py", "_engine.py", "_local.py"}
    late = {
        f"{path.relative_to(SRC).as_posix()}:{line}"
        for path, function in registering
        for line in _late_forks(function)
    }
    assert late == set()


def test_the_guard_sees_a_handler_forked_without_starting_it() -> None:
    def late(fork: str) -> list[int]:
        source = f"def run():\n    handler = storage.register_reply_handler(message)\n    {fork}\n"
        [function] = _registering(_source.parse(source).body)
        return _late_forks(function)

    for fork in (
        "fork_scoped(handler)",
        "handler.fork()",
        "fork_in(handler, scope, start_immediately=False)",
        "parent._fork(handler, daemon=True, start_immediately=now)",
    ):
        assert late(fork) == [3], fork
    assert late("fork_scoped(handler, start_immediately=True)") == []
