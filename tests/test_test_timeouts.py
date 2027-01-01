"""An effect test fits in the default real-time timeout, 5 s, as in Effect.

``@testing.effect`` interrupts a test after 5 s of real time by default, as
``@effect/vitest`` inherits vitest's ``testTimeout``. A busy machine stretches real
time, so a test that needs more than that fails under load (pytest-xdist on a CI
runner): its timing belongs on the ``TestClock``, or it must get faster. A longer
limit is not the fix. The tests in ``tests/_longer_timeouts.txt`` still set one; each is
a bug to fix, listed so the list only shrinks (issue #21). A timeout of 5 s or less
is always allowed.
"""

from __future__ import annotations

import ast
import tomllib
from collections.abc import Callable
from pathlib import Path

import _source
from _inventory import parse
from _source import TESTS

from pyfect.duration import from_input_unsafe, seconds
from pyfect.testing._decorators import settings

_DEFAULT_SECONDS = 5.0
_DECORATORS = frozenset({"effect", "live", "prop", "effect_prop", "live_prop", "layer_fixture"})

LONGER = TESTS / "_longer_timeouts.txt"
"""``path::name timeout  # reason`` per line (``tests/_inventory.py``): the test, or the
module-level name bound to the decorator, still allowed more than 5 s, and the real time it
waits on that the TestClock cannot drive."""


def _listed() -> dict[str, str]:
    return {test: entry.value for test, entry in parse(LONGER.read_text()).items()}


def _longer_timeouts(path: Path) -> dict[str, str]:
    name = path.relative_to(TESTS).as_posix()
    found: dict[str, str] = {}

    def visit(node: ast.AST, owner: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and owner == "":
            owner = node.name
        elif isinstance(node, ast.Assign) and owner == "" and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                owner = target.id
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _DECORATORS
            and ast.unparse(node.func.value).endswith("testing")
        ):
            for keyword in node.keywords:
                value = keyword.value
                if keyword.arg != "timeout" or not isinstance(value, ast.Constant):
                    continue
                assert isinstance(value.value, str | int | float), ast.unparse(value)
                if from_input_unsafe(value.value).to_seconds() > _DEFAULT_SECONDS:
                    key = f"{name}::{owner}"
                    assert key not in found, f"{key} sets two timeouts"
                    found[key] = str(value.value)
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    visit(_source.tree(path), "")
    return found


def _all_longer_timeouts() -> dict[str, str]:
    found: dict[str, str] = {}
    for path in _source.files(TESTS, "test_*.py"):
        if _source.mentions(path, "timeout"):  # the keyword every longer timeout sets
            found |= _longer_timeouts(path)
    return found


def test_the_default_timeout_is_effects() -> None:
    config = tomllib.loads((TESTS.parent / "pyproject.toml").read_text())
    assert "pyfect_timeout" not in config["tool"]["pytest"]["ini_options"]
    assert settings.timeout == seconds(_DEFAULT_SECONDS)


def test_only_listed_tests_take_longer_than_the_default() -> None:
    assert _all_longer_timeouts() == _listed(), (
        "a test that needs more than 5 s of real time is a bug: check timing on the "
        "TestClock or make it faster; delete a fixed test's line from tests/_longer_timeouts.txt"
    )


def _is_timed_test(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr in _DECORATORS:
            return True
    return False


def _is_fixture(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any("fixture" in ast.unparse(decorator) for decorator in node.decorator_list)


def _called_names(node: ast.AST) -> set[str]:
    return {
        call.func.id
        for call in ast.walk(node)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
    }


def _looks_up_fixtures(node: ast.AST) -> bool:
    return any(
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "getfixturevalue"
        for call in ast.walk(node)
    )


def _starts_a_script(node: ast.AST) -> bool:
    """Whether ``node`` runs Python on a file: ``make(sys.executable, [script, ...])`` or
    ``[sys.executable, script, ...]``. A file may import pyfect; ``-c`` code is a line or two."""
    for part in ast.walk(node):
        match part:
            case ast.Call(args=[python, ast.List(elts=[script, *_]), *_]):
                pass
            case ast.List(elts=[python, script, *_]):
                pass
            case _:
                continue
        if ast.unparse(python) == "sys.executable" and not (
            isinstance(script, ast.Constant) and script.value in ("-c", "-m")
        ):
            return True
    return False


def _timed_tests_reaching(path: Path, does: Callable[[ast.AST], bool]) -> list[str]:
    """The timed tests of ``path`` with a body that ``does`` it, or calls a function of the file
    that does (a fixture runs before the limit starts)."""
    functions = {
        node.name: node
        for node in _source.tree(path).body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    reaching = {name for name, node in functions.items() if does(node) and not _is_fixture(node)}
    changed = True
    while changed:
        changed = False
        for name, node in functions.items():
            if name not in reaching and not _is_fixture(node) and _called_names(node) & reaching:
                reaching.add(name)
                changed = True
    name = path.relative_to(TESTS).as_posix()
    return [
        f"{name}::{test}"
        for test, node in functions.items()
        if test in reaching and _is_timed_test(node)
    ]


def test_timed_tests_get_their_fixtures_before_the_timeout_starts() -> None:
    """``request.getfixturevalue`` inside a timed test's body runs the fixture under the
    test's timeout, so a database container's first start (tens of seconds on a CI runner)
    fails whichever test happens to ask first. Fixtures come in as parameters, or through
    a fixture that looks them up."""
    found = [
        test
        for path in _source.files(TESTS, "test_*.py")
        if _source.mentions(path, "getfixturevalue")
        for test in _timed_tests_reaching(path, _looks_up_fixtures)
    ]
    assert found == [], "take the fixture as a parameter (or look it up in a fixture)"


def test_timed_tests_start_no_script_inside_the_timeout() -> None:
    """A script that imports pyfect took 1.4 s to answer on an idle CI runner and 5.5 s on a busy
    one, so ``test_mcp_example.py`` ran out its 5 s. ``testing.layer_fixture`` starts it before
    the timeout does."""
    found = {
        test
        for path in _source.files(TESTS, "test_*.py")
        if _source.mentions(path, "executable")
        for test in _timed_tests_reaching(path, _starts_a_script)
    }
    assert found <= _listed().keys(), f"start it in a fixture: {sorted(found - _listed().keys())}"


def test_the_guard_sees_each_way_to_start_a_script() -> None:
    def starts(source: str) -> bool:
        return _starts_a_script(_source.parse(source))

    assert starts("process.make(sys.executable, [str(EXAMPLE)], stdin=data)")
    assert starts("subprocess.run([sys.executable, SCRIPT, '--flag'])")
    assert not starts("make(sys.executable, ['-c', 'print(1)'])")
    assert not starts("subprocess.run([sys.executable, '-m', 'this'])")
    assert not starts("make('sh', [script])")
