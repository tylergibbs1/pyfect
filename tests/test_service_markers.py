"""Every class a public signature requires is a tag or a ``ServiceMarker``
(an RPC group's handlers, a toolkit's, a middleware's client side), so
``router.serve`` and ``router.to_http_effect`` pass it through like a tag,
as Effect's ``Exclude<R, HttpRouter>`` does (DOGFOOD trawl 7). The router's
own markers (``Requires``, ``Raises``, ...) are unwrapped by ``serve`` and
must not be service markers, or they would leak into the server layer's
requirements.

Requirements are found structurally: every class named in the requirement
position of a return type ``Effect[A, E, R]``, ``Layer[ROut, E, RIn]``,
``Stream[A, E, R]``, ``Sink[..., R]`` or ``Channel[..., Env]`` anywhere in
``src/pyfect`` (through unions, type aliases, string annotations and
``import ... as`` names; type parameters and TypeVars are not classes).
"""

import ast
import collections
import functools
from collections.abc import Iterator
from dataclasses import dataclass

import _source
import pytest

SRC = _source.SRC
ROUTER_MARKERS = SRC / "http" / "router" / "_markers.py"

# Where the requirement sits among each type's parameters.
R_INDEX = {"Effect": 2, "Layer": 2, "Stream": 2, "Sink": 4, "Channel": 6}
NOT_SERVICES = {"Any", "Never", "object"}
TAG_ROOTS = {"Tag", "Reference"}


def _head(expr: ast.expr) -> str:
    while isinstance(expr, ast.Subscript):
        expr = expr.value
    return ast.unparse(expr).split(".")[-1]


def _statements(node: ast.AST) -> Iterator[ast.stmt]:
    """The statements right inside ``node``, those of its ``except`` and ``case`` clauses too."""
    for block in ("body", "handlers", "orelse", "finalbody", "cases"):
        for child in getattr(node, block, ()):
            if isinstance(child, ast.stmt):
                yield child
            else:
                yield from _statements(child)


@dataclass(frozen=True)
class _Return:
    """A function's return type, and what the names in it mean there."""

    type: ast.expr
    where: str
    params: frozenset[str]
    enclosing: str | None
    renames: dict[str, str]


class _Index:
    """Every class, type alias and TypeVar defined under ``src/pyfect``, by name, and every
    function's return type. Each file is read once and its tree dropped: all of them together
    are most of a gigabyte, and definitions are statements, so no expression is walked."""

    def __init__(self) -> None:
        self.bases: dict[str, set[str]] = collections.defaultdict(set)
        self.aliases: dict[str, ast.expr] = {}
        self.typevars: set[str] = set()
        self.returns: list[_Return] = []
        for path in _source.files(SRC):
            self._read(_source.tree(path), str(path.relative_to(SRC)), {}, frozenset(), None)

    def _read(
        self,
        node: ast.AST,
        file: str,
        renames: dict[str, str],
        params: frozenset[str],
        enclosing: str | None,
    ) -> None:
        for child in _statements(node):
            inner_params, inner_class = params, enclosing
            match child:
                case ast.ClassDef(name=name):
                    self.bases[name].update(_head(base) for base in child.bases)
                    inner_params = params | {_param_name(t) for t in child.type_params}
                    inner_class = name
                case ast.FunctionDef() | ast.AsyncFunctionDef():
                    inner_params = params | {_param_name(t) for t in child.type_params}
                    if child.returns is not None:
                        where = f"{file}:{child.lineno}"
                        self.returns.append(
                            _Return(child.returns, where, inner_params, enclosing, renames)
                        )
                case ast.TypeAlias(name=ast.Name(id=name)):
                    self.aliases[name] = child.value
                case ast.Assign(value=ast.Call(func=func)):
                    if _head(func) in {"TypeVar", "ParamSpec", "TypeVarTuple"}:
                        self.typevars.update(t.id for t in child.targets if isinstance(t, ast.Name))
                case ast.ImportFrom():
                    renames.update({a.asname: a.name for a in child.names if a.asname})
                case _:
                    pass
            self._read(child, file, renames, inner_params, inner_class)

    def descends_from(self, name: str, roots: set[str], seen: frozenset[str] = frozenset()) -> bool:
        if name in roots:
            return True
        if name in seen:
            return False
        return any(
            self.descends_from(base, roots, seen | {name}) for base in self.bases.get(name, ())
        )

    def is_requirement(self, name: str) -> bool:
        return self.descends_from(name, TAG_ROOTS | {"ServiceMarker"})


class _Scope:
    def __init__(self, index: _Index, renames: dict[str, str]) -> None:
        self.index = index
        self.renames = renames

    def classes_in(
        self, expr: ast.expr, params: frozenset[str], enclosing: str | None, depth: int = 0
    ) -> Iterator[str]:
        """The class names a requirement type is made of."""
        match expr:
            case ast.BinOp(op=ast.BitOr()):
                yield from self.classes_in(expr.left, params, enclosing, depth)
                yield from self.classes_in(expr.right, params, enclosing, depth)
            case ast.Constant(value=str() as text):
                yield from self.classes_in(_source.parse(text, mode="eval").body, params, enclosing)
            case ast.Subscript() | ast.Name() | ast.Attribute():
                name = _head(expr)
                if name in params or name in self.index.typevars or name in NOT_SERVICES:
                    return
                name = enclosing if name == "Self" and enclosing else self.renames.get(name, name)
                alias = self.index.aliases.get(name)
                if alias is not None and not self.index.is_requirement(name) and depth < 10:
                    yield from self.classes_in(alias, params, enclosing, depth + 1)
                else:
                    yield name
            case _:
                yield ast.unparse(expr)


def _param_name(param: ast.type_param) -> str:
    assert isinstance(param, ast.TypeVar | ast.ParamSpec | ast.TypeVarTuple)
    return param.name


@functools.cache
def _index() -> _Index:
    return _Index()


@functools.cache
def _required_classes() -> dict[str, list[str]]:
    """Each class named as a requirement, with where."""
    index = _index()
    found: dict[str, list[str]] = collections.defaultdict(list)
    for returned in index.returns:
        returns = returned.type
        if isinstance(returns, ast.Constant) and isinstance(returns.value, str):
            returns = _source.parse(returns.value, mode="eval").body
        scope = _Scope(index, returned.renames)
        for sub in ast.walk(returns):
            if not isinstance(sub, ast.Subscript) or _head(sub) not in R_INDEX:
                continue
            args = sub.slice.elts if isinstance(sub.slice, ast.Tuple) else [sub.slice]
            if len(args) > R_INDEX[_head(sub)]:
                requirement = args[R_INDEX[_head(sub)]]
                for name in scope.classes_in(requirement, returned.params, returned.enclosing):
                    found[name].append(returned.where)
    return found


def _router_markers() -> set[str]:
    tree = _source.tree(ROUTER_MARKERS)
    return {node.name for node in tree.body if isinstance(node, ast.ClassDef)}


def test_requirements_are_tags_or_service_markers() -> None:
    index = _index()
    router = _router_markers()
    missing = {
        name: places[:3]
        for name, places in _required_classes().items()
        if name not in router and not index.is_requirement(name)
    }
    assert not missing, (
        "a class required by a signature must be a Tag or subclass "
        f"pyfect.context.ServiceMarker, so router.serve passes it through: {missing}"
    )


def test_the_walk_finds_requirements() -> None:
    """The walk sees the tags, service markers and router markers that
    signatures require."""
    index = _index()
    markers = {name for name in _required_classes() if index.descends_from(name, {"ServiceMarker"})}
    assert {"HandlersFor", "HandlerOf"} <= markers
    assert {"Scope", "HttpRouter", "Generator", "Requires", "GlobalRaises"} <= set(
        _required_classes()
    )


def test_router_markers_are_not_service_markers() -> None:
    index = _index()
    router = _router_markers()
    assert router >= {"Requires", "Raises", "GlobalRequires", "GlobalRaises"}
    leaking = [name for name in router if index.is_requirement(name)]
    assert not leaking, f"router markers would leak through serve: {leaking}"


def test_service_markers_are_never_built() -> None:
    from pyfect.rpc.group import HandlersFor

    with pytest.raises(TypeError, match="type-level marker"):
        HandlersFor()
