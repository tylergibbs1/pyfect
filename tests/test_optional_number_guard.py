"""A condition never tests whether an optional number is truthy: 0 is a value, ``None`` is none.

``cors(max_age=0)`` sent no ``access-control-max-age``, because ``if max_age`` was false for 0
as it is for ``None`` (Effect #10840). So no condition (an ``if``, ``while``, ``assert``, a
conditional expression or a comprehension's ``if``) reads a parameter annotated ``int | None``
or ``float | None`` as a bool: compare it, with ``is None`` for "not given". ``n or default``
as a value is allowed.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator

import _source


def _is_optional_number(annotation: ast.expr | None) -> bool:
    if annotation is None:
        return False
    parts = {part.strip() for part in ast.unparse(annotation).split("|")}
    return "None" in parts and parts != {"None"} and parts <= {"int", "float", "None"}


def _operands(condition: ast.expr) -> Iterator[ast.expr]:
    """What ``condition`` reads as a bool: itself, or what its ``and`` / ``or`` / ``not`` join."""
    if isinstance(condition, ast.BoolOp):
        for value in condition.values:
            yield from _operands(value)
    elif isinstance(condition, ast.UnaryOp) and isinstance(condition.op, ast.Not):
        yield from _operands(condition.operand)
    else:
        yield condition


def _conditions(node: ast.AST) -> list[ast.expr]:
    if isinstance(node, ast.If | ast.IfExp | ast.While | ast.Assert):
        return [node.test]
    return node.ifs if isinstance(node, ast.comprehension) else []


def _truth_tests(nodes: Iterable[ast.AST]) -> set[tuple[int, str]]:
    found: set[tuple[int, str]] = set()
    for function in nodes:
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        args = function.args
        numbers = {
            arg.arg
            for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)
            if _is_optional_number(arg.annotation)
        }
        if not numbers:
            continue
        found |= {
            (operand.lineno, operand.id)
            for node in ast.walk(function)
            for condition in _conditions(node)
            for operand in _operands(condition)
            if isinstance(operand, ast.Name) and operand.id in numbers
        }
    return found


def test_no_condition_reads_an_optional_number_as_a_bool() -> None:
    found = [
        f"{path.relative_to(_source.SRC)}:{line} {name}"
        for path in _source.files(_source.SRC)
        for line, name in sorted(_truth_tests(_source.walk(path)))
    ]
    assert not found, f"compare with `is None` (0 is a value): {found}"


def test_the_guard_sees_each_kind_of_condition() -> None:
    source = """
def f(a: int | None, b: None | float, c: int, d: str | None):
    x = 1 if a else 2
    if c and not b: pass
    y = [i for i in z if a]
    while c or a: pass
    ok = a or 5
    if a is not None or b == 0 or d: pass
"""
    assert _truth_tests(ast.walk(_source.parse(source))) == {(3, "a"), (4, "b"), (5, "a"), (6, "a")}
