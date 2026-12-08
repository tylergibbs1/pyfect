"""Collections and pure utilities: the data modules Python's built-in
types and standard library already cover (Array, Record, Iterable, Chunk,
Number, String, ...), the ones pyfect ports because the standard library
lacks them (Equal-keyed HashMap / HashSet, Trie, BigDecimal, SemVer, the
binary encodings) and the pure helpers ported earlier (Duration,
ByteSize, HashRing). Effect v4 has no RedBlackTree, SortedMap or SortedSet."""

from api_coverage import Cluster, Module

ISINSTANCE = "`TypeId` symbols and `is*` guards"
ORDER = "Order, Equivalence, Combiner, Reducer"
COLLECTIONS = "Array, Iterable, NonEmptyIterable, Chunk, Tuple, Record, Struct"
SCALARS = "Number, BigInt, Boolean, String, RegExp, Bytes"
EQUAL_KEYED = "HashMap, HashSet, MutableHashMap, MutableHashSet"
MUTABLE = "MutableList, MutableRef"
UNDEFINED_OR = "UndefinedOr, Ordering"
DURATION = "Duration"
STDLIB = "TextDiff, Path, net"
DO = "Do / bind / Option.gen"


def _rows(key: str, table: dict[str, str]) -> dict[str, tuple[str, str]]:
    return {name: (key, said) for name, said in table.items()}


def _compare(*names: str) -> dict[str, str]:
    """The ``Order``-derived exports of a module, said with operators."""
    said = {
        "Order": "`<` / `sorted`",
        "Equivalence": "`==`",
        "equals": "`==`",
        "isLessThan": "`<`",
        "isLessThanOrEqualTo": "`<=`",
        "isGreaterThan": "`>`",
        "isGreaterThanOrEqualTo": "`>=`",
        "between": "`low <= x <= high`",
        "clamp": "`min(max(x, low), high)`",
        "min": "`min`",
        "max": "`max`",
        "ReducerSum": "`sum`",
        "ReducerMultiply": "`math.prod`",
        "ReducerMax": "`max`",
        "ReducerMin": "`min`",
        "CombinerMax": "`max`",
        "CombinerMin": "`min`",
        "ReducerAnd": "`all`",
        "ReducerOr": "`any`",
        "ReducerConcat": "`''.join`",
    }
    return {name: said[name] for name in names}


ARRAY = Module(
    "Array",
    "effect/src/Array.ts",
    (),
    pythonic={
        **_rows(
            COLLECTIONS,
            {
                "Array": "`list`",
                "make": "`[a, b]`",
                "allocate": "`[None] * n`",
                "makeBy": "`[f(i) for i in range(n)]`",
                "range": "`list(range(start, end + 1))`",
                "replicate": "`[a] * n`",
                "fromIterable": "`list(it)`",
                "ensure": "`x if isinstance(x, list) else [x]`",
                "fromRecord": "`list(d.items())`",
                "fromOption": "`[] if o is None else [o.value]`",
                "match": "`match xs: case []: ... case [head, *tail]: ...`",
                "matchLeft": "`match xs: case [head, *tail]`",
                "matchRight": "`match xs: case [*init, last]`",
                "prepend": "`[a, *xs]`",
                "prependAll": "`[*ys, *xs]`",
                "append": "`[*xs, a]`",
                "appendAll": "`[*xs, *ys]`",
                "scan": "`itertools.accumulate(xs, f, initial=z)`",
                "scanRight": "`accumulate(reversed(xs), f, initial=z)`",
                "isArray": "`isinstance(x, list)`",
                "isArrayEmpty": "`not xs`",
                "isReadonlyArrayEmpty": "`not xs`",
                "isArrayNonEmpty": "`bool(xs)`",
                "isReadonlyArrayNonEmpty": "`bool(xs)`",
                "length": "`len(xs)`",
                "isCanonicalArrayIndex": "`isinstance(i, int) and i >= 0`",
                "isOutOfBounds": "`not 0 <= i < len(xs)`",
                "get": "`xs[i] if 0 <= i < len(xs) else None`",
                "getUnsafe": "`xs[i]`",
                "unprepend": "`head, *tail = xs`",
                "unappend": "`*init, last = xs`",
                "head": "`xs[0] if xs else None`",
                "headNonEmpty": "`xs[0]`",
                "last": "`xs[-1] if xs else None`",
                "lastNonEmpty": "`xs[-1]`",
                "tail": "`xs[1:]`",
                "tailNonEmpty": "`xs[1:]`",
                "init": "`xs[:-1]`",
                "initNonEmpty": "`xs[:-1]`",
                "take": "`xs[:n]`",
                "takeRight": "`xs[-n:]`",
                "takeWhile": "`list(itertools.takewhile(p, xs))`",
                "takeWhileFilter": "`takewhile` over a comprehension",
                "span": "`takewhile` / `dropwhile`",
                "drop": "`xs[n:]`",
                "dropRight": "`xs[:-n]`",
                "dropWhile": "`list(itertools.dropwhile(p, xs))`",
                "dropWhileFilter": "`dropwhile` over a comprehension",
                "findFirstIndex": "`next((i for i, x in enumerate(xs) if p(x)), None)`",
                "findLastIndex": "`next((i for i in reversed(range(len(xs))) if p(xs[i])), None)`",
                "findFirst": "`next((x for x in xs if p(x)), None)`",
                "findFirstWithIndex": "`next(((x, i) for i, x in enumerate(xs) if p(x)), None)`",
                "findLast": "`next((x for x in reversed(xs) if p(x)), None)`",
                "insertAt": "`[*xs[:i], a, *xs[i:]]`",
                "replace": "`[*xs[:i], a, *xs[i + 1:]]`",
                "modify": "`[*xs[:i], f(xs[i]), *xs[i + 1:]]`",
                "remove": "`[*xs[:i], *xs[i + 1:]]`",
                "reverse": "`xs[::-1]`",
                "sort": "`sorted(xs, key=)`",
                "sortWith": "`sorted(xs, key=f)`",
                "sortBy": "`sorted(xs, key=lambda x: (k1(x), k2(x)))`",
                "zip": "`list(zip(xs, ys))`",
                "zipWith": "`list(map(f, xs, ys))`",
                "unzip": "`zip(*pairs)`",
                "intersperse": "`[y for x in xs for y in (sep, x)][1:]`",
                "modifyHeadNonEmpty": "`[f(xs[0]), *xs[1:]]`",
                "setHeadNonEmpty": "`[a, *xs[1:]]`",
                "modifyLastNonEmpty": "`[*xs[:-1], f(xs[-1])]`",
                "setLastNonEmpty": "`[*xs[:-1], a]`",
                "rotate": "`xs[-n:] + xs[:-n]`",
                "containsWith": "`any(eq(x, a) for x in xs)`",
                "contains": "`a in xs`",
                "chop": "a `while` loop over the rest",
                "splitAt": "`xs[:n], xs[n:]`",
                "splitAtNonEmpty": "`xs[:n], xs[n:]`",
                "split": "`itertools.batched` with `ceil(len / n)`",
                "splitWhere": "`takewhile` / `dropwhile` on `not p`",
                "copy": "`list(xs)`",
                "pad": "`(xs + [fill] * n)[:n]`",
                "chunksOf": "`itertools.batched(xs, n)`",
                "window": "`itertools.pairwise` / slices",
                "groupWith": "`itertools.groupby`",
                "group": "`itertools.groupby(xs)`",
                "groupBy": "a `defaultdict(list)` loop",
                "unionWith": "`dict.fromkeys([*xs, *ys])`",
                "union": "`list(dict.fromkeys([*xs, *ys]))`",
                "intersectionWith": "`[x for x in xs if x in ys]`",
                "intersection": "`[x for x in xs if x in ys]`",
                "differenceWith": "`[x for x in xs if x not in ys]`",
                "difference": "`[x for x in xs if x not in ys]`",
                "empty": "`[]`",
                "of": "`[a]`",
                "map": "`[f(x, i) for i, x in enumerate(xs)]`",
                "flatMap": "`[y for x in xs for y in f(x)]`",
                "flatten": "`list(itertools.chain.from_iterable(xss))`",
                "getSomes": "`[o.value for o in xs if o is not None]`",
                "getFailures": "`[r.error for r in xs if isinstance(r, Err)]`",
                "getSuccesses": "`[r.value for r in xs if isinstance(r, Ok)]`",
                "filterMap": "a comprehension with a walrus",
                "filter": "`[x for x in xs if p(x)]`",
                "partition": "two comprehensions",
                "separate": "two comprehensions over `Result`s",
                "reduce": "`functools.reduce(f, xs, z)`",
                "reduceRight": "`functools.reduce(f, reversed(xs), z)`",
                "liftPredicate": "`[a] if p(a) else []`",
                "liftOption": "a comprehension",
                "fromNullishOr": "`[] if a is None else [a]`",
                "liftNullishOr": "a comprehension",
                "flatMapNullishOr": "a comprehension skipping `None`",
                "liftResult": "a comprehension",
                "every": "`all(p(x) for x in xs)`",
                "some": "`any(p(x) for x in xs)`",
                "extend": "`[f(xs[i:]) for i in range(len(xs))]`",
                "min": "`min(xs, key=)`",
                "max": "`max(xs, key=)`",
                "unfold": "a generator",
                "makeOrder": "`<` on lists",
                "makeEquivalence": "`==` on lists",
                "forEach": "`for`",
                "dedupeWith": "a loop",
                "dedupe": "`list(dict.fromkeys(xs))`",
                "dedupeAdjacentWith": "`[k for k, _ in itertools.groupby(xs, key=)]`",
                "dedupeAdjacent": "`[k for k, _ in itertools.groupby(xs)]`",
                "join": "`sep.join(xs)`",
                "mapAccum": "a loop",
                "cartesianWith": "`[f(x, y) for x, y in itertools.product(xs, ys)]`",
                "cartesian": "`list(itertools.product(xs, ys))`",
                "getReadonlyReducerConcat": "`list(itertools.chain(...))`",
                "makeReducerConcat": "`list(itertools.chain(...))`",
                "countBy": "`sum(1 for x in xs if p(x))`",
            },
        ),
        **_rows(
            DO,
            {
                "Do": "a comprehension's locals",
                "bind": "a comprehension's `for`",
                "bindTo": "a comprehension's `for`",
                "let": "a walrus in a comprehension",
            },
        ),
    },
)

CHUNK = Module(
    "Chunk",
    "effect/src/Chunk.ts",
    (),
    pythonic={
        **_rows(ISINSTANCE, {"isChunk": "`isinstance(x, tuple)`"}),
        **_rows(
            COLLECTIONS,
            {
                "makeEquivalence": "`==` on tuples",
                "empty": "`()`",
                "make": "`(a, b)`",
                "of": "`(a,)`",
                "fromIterable": "`tuple(it)`",
                "toArray": "`list(c)`",
                "toReadonlyArray": "`list(c)`",
                "reverse": "`c[::-1]`",
                "get": "`c[i] if 0 <= i < len(c) else None`",
                "fromArrayUnsafe": "`tuple(xs)`",
                "fromNonEmptyArrayUnsafe": "`tuple(xs)`",
                "getUnsafe": "`c[i]`",
                "append": "`(*c, a)`",
                "prepend": "`(a, *c)`",
                "take": "`c[:n]`",
                "drop": "`c[n:]`",
                "dropRight": "`c[:-n]`",
                "dropWhile": "`tuple(itertools.dropwhile(p, c))`",
                "prependAll": "`(*d, *c)`",
                "appendAll": "`(*c, *d)`",
                "filterMap": "a comprehension with a walrus",
                "filter": "`tuple(x for x in c if p(x))`",
                "filterMapWhile": "`takewhile` over a comprehension",
                "compact": "`tuple(o.value for o in c if o is not None)`",
                "flatMap": "`tuple(y for x in c for y in f(x))`",
                "forEach": "`for`",
                "flatten": "`tuple(itertools.chain.from_iterable(cs))`",
                "chunksOf": "`tuple(itertools.batched(c, n))`",
                "intersection": "`tuple(x for x in c if x in d)`",
                "isEmpty": "`not c`",
                "isNonEmpty": "`bool(c)`",
                "head": "`c[0] if c else None`",
                "headUnsafe": "`c[0]`",
                "headNonEmpty": "`c[0]`",
                "last": "`c[-1] if c else None`",
                "lastUnsafe": "`c[-1]`",
                "lastNonEmpty": "`c[-1]`",
                "map": "`tuple(f(x, i) for i, x in enumerate(c))`",
                "mapAccum": "a loop",
                "partition": "two comprehensions",
                "separate": "two comprehensions over `Result`s",
                "size": "`len(c)`",
                "sort": "`tuple(sorted(c, key=))`",
                "sortWith": "`tuple(sorted(c, key=f))`",
                "splitAt": "`c[:n], c[n:]`",
                "splitNonEmptyAt": "`c[:n], c[n:]`",
                "split": "`itertools.batched` with `ceil(len / n)`",
                "splitWhere": "`takewhile` / `dropwhile` on `not p`",
                "tail": "`c[1:] if c else None`",
                "tailNonEmpty": "`c[1:]`",
                "takeRight": "`c[-n:]`",
                "takeWhile": "`tuple(itertools.takewhile(p, c))`",
                "union": "`tuple(dict.fromkeys((*c, *d)))`",
                "dedupe": "`tuple(dict.fromkeys(c))`",
                "dedupeAdjacent": "`tuple(k for k, _ in itertools.groupby(c))`",
                "unzip": "`zip(*pairs)`",
                "zipWith": "`tuple(map(f, c, d))`",
                "zip": "`tuple(zip(c, d))`",
                "remove": "`(*c[:i], *c[i + 1:])`",
                "modify": "`(*c[:i], f(c[i]), *c[i + 1:])`",
                "replace": "`(*c[:i], a, *c[i + 1:])`",
                "makeBy": "`tuple(f(i) for i in range(n))`",
                "range": "`tuple(range(start, end + 1))`",
                "contains": "`a in c`",
                "containsWith": "`any(eq(x, a) for x in c)`",
                "findFirst": "`next((x for x in c if p(x)), None)`",
                "findFirstIndex": "`next((i for i, x in enumerate(c) if p(x)), None)`",
                "findLast": "`next((x for x in reversed(c) if p(x)), None)`",
                "findLastIndex": "`next((i for i in reversed(range(len(c))) if p(c[i])), None)`",
                "every": "`all(p(x) for x in c)`",
                "some": "`any(p(x) for x in c)`",
                "join": "`sep.join(c)`",
                "reduce": "`functools.reduce(f, c, z)`",
                "reduceRight": "`functools.reduce(f, reversed(c), z)`",
                "differenceWith": "`tuple(x for x in c if x not in d)`",
                "difference": "`tuple(x for x in c if x not in d)`",
            },
        ),
    },
)

ITERABLE = Module(
    "Iterable",
    "effect/src/Iterable.ts",
    (),
    pythonic=_rows(
        COLLECTIONS,
        {
            "makeBy": "`map(f, itertools.count())`",
            "range": "`range(start, end + 1)` / `itertools.count`",
            "replicate": "`itertools.repeat(a, n)`",
            "repeat": "`itertools.chain.from_iterable(itertools.repeat(it, n))`",
            "forever": "`itertools.cycle(it)`",
            "fromRecord": "`d.items()`",
            "prepend": "`itertools.chain([a], it)`",
            "prependAll": "`itertools.chain(other, it)`",
            "append": "`itertools.chain(it, [a])`",
            "appendAll": "`itertools.chain(it, other)`",
            "scan": "`itertools.accumulate(it, f, initial=z)`",
            "isEmpty": "`next(iter(it), sentinel) is sentinel`",
            "size": "`sum(1 for _ in it)`",
            "head": "`next(iter(it), None)`",
            "headUnsafe": "`next(iter(it))`",
            "take": "`itertools.islice(it, n)`",
            "takeWhile": "`itertools.takewhile(p, it)`",
            "drop": "`itertools.islice(it, n, None)`",
            "findFirst": "`next((x for x in it if p(x)), None)`",
            "findLast": "a loop keeping the last match",
            "zip": "`zip(a, b)`",
            "zipWith": "`map(f, a, b)`",
            "intersperse": "a generator",
            "containsWith": "`any(eq(x, a) for x in it)`",
            "contains": "`a in it`",
            "chunksOf": "`itertools.batched(it, n)`",
            "groupWith": "`itertools.groupby`",
            "group": "`itertools.groupby(it)`",
            "groupBy": "a `defaultdict(list)` loop",
            "empty": "`iter(())`",
            "of": "`iter((a,))`",
            "map": "`map(f, it)` / a generator",
            "flatMap": "`(y for x in it for y in f(x))`",
            "flatten": "`itertools.chain.from_iterable(its)`",
            "filterMap": "a generator with a walrus",
            "filterMapWhile": "`takewhile` over a generator",
            "getSomes": "`(o.value for o in it if o is not None)`",
            "getFailures": "`(r.error for r in it if isinstance(r, Err))`",
            "getSuccesses": "`(r.value for r in it if isinstance(r, Ok))`",
            "filter": "`filter(p, it)` / a generator",
            "flatMapNullishOr": "a generator skipping `None`",
            "some": "`any(p(x) for x in it)`",
            "unfold": "a generator",
            "forEach": "`for`",
            "reduce": "`functools.reduce(f, it, z)`",
            "dedupeAdjacentWith": "`(k for k, _ in itertools.groupby(it, key=))`",
            "dedupeAdjacent": "`(k for k, _ in itertools.groupby(it))`",
            "cartesianWith": "`itertools.starmap(f, itertools.product(a, b))`",
            "cartesian": "`itertools.product(a, b)`",
            "countBy": "`sum(1 for x in it if p(x))`",
        },
    ),
)

NON_EMPTY_ITERABLE = Module(
    "NonEmptyIterable",
    "effect/src/NonEmptyIterable.ts",
    (),
    pythonic=_rows(
        COLLECTIONS,
        {
            "nonEmpty": "a non-empty `tuple[A, *tuple[A, ...]]`",
            "unprepend": "`head, *tail = xs`",
        },
    ),
)

RECORD = Module(
    "Record",
    "effect/src/Record.ts",
    (),
    pythonic=_rows(
        COLLECTIONS,
        {
            "empty": "`{}`",
            "isEmptyRecord": "`not d`",
            "isEmptyReadonlyRecord": "`not d`",
            "fromIterableWith": "`dict(f(x) for x in it)`",
            "fromIterableBy": "`{key(x): x for x in it}`",
            "fromEntries": "`dict(pairs)`",
            "collect": "`[f(k, v) for k, v in d.items()]`",
            "toEntries": "`list(d.items())`",
            "size": "`len(d)`",
            "has": "`k in d`",
            "get": "`d.get(k)`",
            "modify": "`{**d, k: f(d[k])}`",
            "replace": "`{**d, k: v}` when `k in d`",
            "remove": "`{k2: v for k2, v in d.items() if k2 != k}`",
            "pop": "`d.pop(k, None)` on a copy",
            "map": "`{k: f(v, k) for k, v in d.items()}`",
            "mapKeys": "`{f(k, v): v for k, v in d.items()}`",
            "mapEntries": "`dict(f(v, k) for k, v in d.items())`",
            "filterMap": "a dict comprehension with a walrus",
            "filter": "`{k: v for k, v in d.items() if p(v, k)}`",
            "getSomes": "`{k: o.value for k, o in d.items() if o is not None}`",
            "getFailures": "a dict comprehension over `Err`",
            "getSuccesses": "a dict comprehension over `Ok`",
            "partition": "two dict comprehensions",
            "separate": "two dict comprehensions over `Result`s",
            "keys": "`list(d)`",
            "values": "`list(d.values())`",
            "set": "`{**d, k: v}`",
            "assignProperty": "`{**d, k: v}`",
            "isSubrecordBy": "`all(k in b and eq(v, b[k]) for k, v in a.items())`",
            "isSubrecord": "`a.items() <= b.items()`",
            "reduce": "`functools.reduce` over `d.items()`",
            "every": "`all(p(v, k) for k, v in d.items())`",
            "some": "`any(p(v, k) for k, v in d.items())`",
            "union": "`a | b` / a comprehension combining shared keys",
            "intersection": "`{k: f(a[k], b[k]) for k in a.keys() & b.keys()}`",
            "difference": "`{k: v for k, v in (a | b).items() if (k in a) != (k in b)}`",
            "makeEquivalence": "`==` on dicts",
            "singleton": "`{k: v}`",
            "makeReducerUnion": "`functools.reduce(operator.or_, ds, {})`",
            "makeReducerIntersection": "`functools.reduce` over key intersections",
            "findFirst": "`next(((k, v) for k, v in d.items() if p(v, k)), None)`",
        },
    ),
)

TUPLE = Module(
    "Tuple",
    "effect/src/Tuple.ts",
    (),
    pythonic=_rows(
        COLLECTIONS,
        {
            "make": "`(a, b)`",
            "get": "`t[i]`",
            "pick": "`tuple(t[i] for i in indices)`",
            "omit": "`tuple(x for i, x in enumerate(t) if i not in indices)`",
            "appendElement": "`(*t, a)`",
            "appendElements": "`(*t, *u)`",
            "evolve": "`tuple(f(x) for f, x in zip(fs, t))`",
            "renameIndices": "`tuple(t[i] for i in order)`",
            "map": "`tuple(map(f, t))`",
            "mapPick": "a comprehension over the indices",
            "mapOmit": "a comprehension skipping the indices",
            "makeEquivalence": "`==` on tuples",
            "makeOrder": "`<` on tuples",
            "isTupleOf": "`isinstance(x, tuple) and len(x) == n`",
            "isTupleOfAtLeast": "`isinstance(x, tuple) and len(x) >= n`",
            "makeCombiner": "a comprehension over `zip`",
            "makeReducer": "`functools.reduce` over `zip`",
        },
    ),
)

STRUCT = Module(
    "Struct",
    "effect/src/Struct.ts",
    (),
    pythonic=_rows(
        COLLECTIONS,
        {
            "get": "`s.field` / `d[k]`",
            "keys": "`dataclasses.fields(s)` / `list(d)`",
            "pick": "`{k: d[k] for k in keys}`",
            "omit": "`{k: v for k, v in d.items() if k not in keys}`",
            "assign": "`{**a, **b}` / `copy.replace(s, **b)`",
            "evolve": "`copy.replace(s, field=f(s.field))`",
            "evolveKeys": "`{f(k): v for k, v in d.items()}`",
            "evolveEntries": "`dict(f(k, v) for k, v in d.items())`",
            "renameKeys": "`{names.get(k, k): v for k, v in d.items()}`",
            "makeEquivalence": "`==` on dataclasses",
            "makeOrder": "`@dataclass(order=True)`",
            "lambda": "a `lambda`",
            "map": "`{k: f(v) for k, v in d.items()}`",
            "mapPick": "a dict comprehension over the keys",
            "mapOmit": "a dict comprehension skipping the keys",
            "makeCombiner": "a dict comprehension over shared keys",
            "makeReducer": "`functools.reduce` over the fields",
            "Record": "`dict`",
        },
    ),
)

NUMBER = Module(
    "Number",
    "effect/src/Number.ts",
    (),
    pythonic={
        **_rows(ISINSTANCE, {"isNumber": "`isinstance(x, (int, float))`"}),
        **_rows(
            ORDER,
            _compare(
                "Order",
                "Equivalence",
                "isLessThan",
                "isLessThanOrEqualTo",
                "isGreaterThan",
                "isGreaterThanOrEqualTo",
                "between",
                "clamp",
                "min",
                "max",
                "ReducerSum",
                "ReducerMultiply",
                "ReducerMax",
                "ReducerMin",
            ),
        ),
        **_rows(
            SCALARS,
            {
                "Number": "`float`",
                "sum": "`a + b`",
                "multiply": "`a * b`",
                "subtract": "`a - b`",
                "divide": "`a / b if b else None`",
                "divideUnsafe": "`a / b`",
                "increment": "`n + 1`",
                "decrement": "`n - 1`",
                "sign": "`(n > 0) - (n < 0)`",
                "sumAll": "`sum(xs)`",
                "multiplyAll": "`math.prod(xs)`",
                "remainder": (
                    "`float(Decimal(repr(a)) % Decimal(repr(b)))` (decimal-exact, as Effect's)"
                ),
                "nextPow2": "`1 << (n - 1).bit_length()`",
                "parse": "`float(s)` in a `try`",
                "round": (
                    "`math.floor(n * 10**d + 0.5) / 10**d`"
                    " (`Math.round`; `round` rounds half to even)"
                ),
            },
        ),
    },
)

BIG_INT = Module(
    "BigInt",
    "effect/src/BigInt.ts",
    ("pyfect.big_int",),
    pythonic={
        **_rows(ISINSTANCE, {"isBigInt": "`isinstance(x, int)`"}),
        **_rows(
            ORDER,
            _compare(
                "Order",
                "Equivalence",
                "isLessThan",
                "isLessThanOrEqualTo",
                "isGreaterThan",
                "isGreaterThanOrEqualTo",
                "between",
                "clamp",
                "min",
                "max",
                "ReducerSum",
                "ReducerMultiply",
                "CombinerMax",
                "CombinerMin",
            ),
        ),
        **_rows(
            SCALARS,
            {
                "BigInt": "`int`",
                "sum": "`a + b`",
                "multiply": "`a * b`",
                "subtract": "`a - b`",
                "divide": "truncating division, `None` for zero",
                "divideUnsafe": "truncating division",
                "increment": "`n + 1`",
                "decrement": "`n - 1`",
                "sign": "`(n > 0) - (n < 0)`",
                "abs": "`abs(n)`",
                "gcd": "`math.gcd(a, b)`",
                "lcm": "`math.lcm(a, b)`",
                "sqrtUnsafe": "`math.isqrt(n)`",
                "sqrt": "`math.isqrt(n) if n >= 0 else None`",
                "sumAll": "`sum(xs)`",
                "multiplyAll": "`math.prod(xs)`",
                "toNumber": "`float(n)`",
                "fromString": "`int(s)` in a `try`",
                "fromNumber": "`int(x)` when `x.is_integer()`",
                "remainder": "`math.fmod`-signed `%`",
            },
        ),
    },
)

BIG_DECIMAL = Module(
    "BigDecimal",
    "effect/src/BigDecimal.ts",
    ("pyfect.big_decimal", "pyfect.big_decimal:BigDecimal"),
    renamed={"scale": "pyfect.big_decimal.BigDecimal.rescale"},
    pythonic={
        **_rows(ISINSTANCE, {"isBigDecimal": "`isinstance(x, BigDecimal)`"}),
        **_rows(
            ORDER,
            _compare(
                "Order",
                "Equivalence",
                "equals",
                "isLessThan",
                "isLessThanOrEqualTo",
                "isGreaterThan",
                "isGreaterThanOrEqualTo",
                "min",
                "max",
            ),
        ),
    },
)

BOOLEAN = Module(
    "Boolean",
    "effect/src/Boolean.ts",
    (),
    pythonic={
        **_rows(ISINSTANCE, {"isBoolean": "`isinstance(x, bool)`"}),
        **_rows(ORDER, _compare("Order", "Equivalence", "ReducerAnd", "ReducerOr")),
        **_rows(
            SCALARS,
            {
                "Boolean": "`bool`",
                "match": "`on_true() if b else on_false()`",
                "not": "`not a`",
                "and": "`a and b`",
                "nand": "`not (a and b)`",
                "or": "`a or b`",
                "nor": "`not (a or b)`",
                "xor": "`a != b`",
                "eqv": "`a == b`",
                "implies": "`not a or b`",
                "every": "`all(bs)`",
                "some": "`any(bs)`",
            },
        ),
    },
)

STRING = Module(
    "String",
    "effect/src/String.ts",
    ("pyfect.case",),
    pythonic={
        **_rows(ISINSTANCE, {"isString": "`isinstance(x, str)`"}),
        **_rows(ORDER, _compare("Order", "Equivalence", "ReducerConcat")),
        **_rows(
            SCALARS,
            {
                "String": "`str`",
                "empty": "`''`",
                "concat": "`a + b`",
                "toUpperCase": "`s.upper()`",
                "toLowerCase": "`s.lower()`",
                "capitalize": "`s[:1].upper() + s[1:]`",
                "uncapitalize": "`s[:1].lower() + s[1:]`",
                "replace": "`s.replace(old, new, 1)` / `re.sub(..., count=1)`",
                "trim": "`s.strip()`",
                "trimStart": "`s.lstrip()`",
                "trimEnd": "`s.rstrip()`",
                "slice": "`s[start:end]`",
                "isEmpty": "`not s`",
                "isNonEmpty": "`bool(s)`",
                "length": "`len(s)`",
                "split": "`s.split(sep)` / `re.split`",
                "includes": "`sub in s`",
                "startsWith": "`s.startswith(p)`",
                "endsWith": "`s.endswith(p)`",
                "charCodeAt": "`ord(s[i])`",
                "substring": "`s[start:end]`",
                "at": "`s[i] if -len(s) <= i < len(s) else None`",
                "charAt": "`s[i] if 0 <= i < len(s) else None`",
                "codePointAt": "`ord(s[i])`",
                "indexOf": "`s.find(sub)`, `None` for `-1`",
                "lastIndexOf": "`s.rfind(sub)`, `None` for `-1`",
                "localeCompare": "`locale.strcoll(a, b)`",
                "match": "`re.search(pattern, s)`",
                "matchAll": "`re.finditer(pattern, s)`",
                "normalize": "`unicodedata.normalize(form, s)`",
                "padEnd": "`s.ljust(n, fill)`",
                "padStart": "`s.rjust(n, fill)`",
                "repeat": "`s * n`",
                "replaceAll": "`s.replace(old, new)` / `re.sub`",
                "search": "`re.search(pattern, s).start()`",
                "toLocaleLowerCase": "`s.lower()`",
                "toLocaleUpperCase": "`s.upper()`",
                "takeLeft": "`s[:n]`",
                "takeRight": "`s[-n:]`",
                "linesIterator": "`s.splitlines()`",
                "linesWithSeparators": "`s.splitlines(keepends=True)`",
                "stripMarginWith": "`textwrap.dedent` / a line loop",
                "stripMargin": "`textwrap.dedent`",
            },
        ),
    },
)

REG_EXP = Module(
    "RegExp",
    "effect/src/RegExp.ts",
    (),
    pythonic={
        **_rows(ISINSTANCE, {"isRegExp": "`isinstance(x, re.Pattern)`"}),
        **_rows(SCALARS, {"RegExp": "`re.compile`", "escape": "`re.escape`"}),
    },
)

BYTES = Module(
    "Bytes",
    "effect/src/Bytes.ts",
    (),
    pythonic={
        **_rows(SCALARS, {"concat": "`a + b` / `b''.join(parts)`"}),
        **_rows(ORDER, _compare("Equivalence", "Order")),
    },
)

ORDERING = Module(
    "Ordering",
    "effect/src/Ordering.ts",
    (),
    pythonic=_rows(
        UNDEFINED_OR,
        {
            "reverse": "`-o`",
            "match": "`match o: case -1: ... case 0: ... case 1: ...`",
            "Reducer": "`next((o for o in os if o), 0)`",
        },
    ),
)

UNDEFINED_OR_MODULE = Module(
    "UndefinedOr",
    "effect/src/UndefinedOr.ts",
    (),
    pythonic=_rows(
        UNDEFINED_OR,
        {
            "map": "`None if x is None else f(x)`",
            "match": "`on_none() if x is None else on_some(x)`",
            "getOrThrowWith": "`if x is None: raise ...`",
            "getOrThrow": "`if x is None: raise ...`",
            "liftThrowable": "a `try` returning `None`",
            "makeReducer": "`functools.reduce` skipping `None`",
            "makeCombinerFailFast": "`None if None in (a, b) else f(a, b)`",
            "makeReducerFailFast": "`functools.reduce` stopping at `None`",
        },
    ),
)

COMBINER = Module(
    "Combiner",
    "effect/src/Combiner.ts",
    (),
    pythonic=_rows(
        ORDER,
        {
            "make": "a two-argument function",
            "flip": "`lambda a, b: f(b, a)`",
            "min": "`min`",
            "max": "`max`",
            "first": "`lambda a, _: a`",
            "last": "`lambda _, b: b`",
            "constant": "`lambda _a, _b: c`",
            "intercalate": "`sep.join`",
        },
    ),
)

REDUCER = Module(
    "Reducer",
    "effect/src/Reducer.ts",
    (),
    pythonic=_rows(
        ORDER,
        {"make": "`functools.reduce(f, xs, initial)`", "flip": "`lambda a, b: f(b, a)`"},
    ),
)

_DURATION = {
    "isDuration": "`isinstance(d, duration.Duration)`",
    "matchPair": "`d.match(...)` on each, or a `match` on both `.value`s",
}

_DURATION_METHODS = {
    effect: f"pyfect.duration.Duration.{python}"
    for effect, python in {
        "isFinite": "is_finite",
        "isZero": "is_zero",
        "isNegative": "is_negative",
        "isPositive": "is_positive",
        "abs": "abs",
        "negate": "negate",
        "match": "match",
        "divide": "divide",
        "divideUnsafe": "divide_unsafe",
        "times": "times",
        "subtract": "subtract",
        "sum": "sum",
        "parts": "parts",
        "format": "format",
        "formatIso": "format_iso",
        "between": "between",
        "min": "min",
        "max": "max",
        "clamp": "clamp",
    }.items()
}

DURATION_MODULE = Module(
    "Duration",
    "effect/src/Duration.ts",
    ("pyfect.duration",),
    renamed=_DURATION_METHODS,
    pythonic={
        **_rows(DURATION, _DURATION),
        **_rows(
            ORDER,
            _compare(
                "Order",
                "Equivalence",
                "isLessThan",
                "isLessThanOrEqualTo",
                "isGreaterThan",
                "isGreaterThanOrEqualTo",
                "equals",
                "ReducerSum",
                "CombinerMax",
                "CombinerMin",
            ),
        ),
    },
)

BYTE_SIZE = Module(
    "ByteSize",
    "effect/src/ByteSize.ts",
    ("pyfect.byte_size",),
    pythonic={
        **_rows(
            SCALARS,
            {
                "toBigInt": "the `int` itself (`ByteSize` is a `NewType` of `int`)",
                "toNumber": "`float(size)`",
                "toNumberUnsafe": "`float(size)`",
            },
        ),
        **_rows(
            ORDER,
            _compare(
                "Order",
                "Equivalence",
                "between",
                "min",
                "max",
                "clamp",
                "isLessThan",
                "isLessThanOrEqualTo",
                "isGreaterThan",
                "isGreaterThanOrEqualTo",
                "equals",
                "ReducerSum",
                "CombinerMax",
                "CombinerMin",
            ),
        ),
    },
)


def _equal_keyed(name: str, module: str) -> Module:
    return Module(
        name,
        f"effect/src/{name}.ts",
        (f"pyfect.{module}:{name}",),
        pythonic={
            **_rows(ISINSTANCE, {f"is{name}": f"`isinstance(x, {name})`"}),
            **_rows(EQUAL_KEYED, {"size": "`len(m)`"}),
        },
    )


HASH_MAP = _equal_keyed("HashMap", "hash_map")
HASH_SET = _equal_keyed("HashSet", "hash_set")
MUTABLE_HASH_MAP = _equal_keyed("MutableHashMap", "mutable_hash_map")
MUTABLE_HASH_SET = _equal_keyed("MutableHashSet", "mutable_hash_set")

MUTABLE_LIST = Module(
    "MutableList",
    "effect/src/MutableList.ts",
    (),
    pythonic=_rows(
        MUTABLE,
        {
            "Empty": "an empty `deque`",
            "make": "`collections.deque()`",
            "append": "`q.append(a)`",
            "prepend": "`q.appendleft(a)`",
            "prependAll": "`q.extendleft(reversed(xs))`",
            "prependAllUnsafe": "`q.extendleft(reversed(xs))`",
            "appendAll": "`q.extend(xs)`",
            "appendAllUnsafe": "`q.extend(xs)`",
            "clear": "`q.clear()`",
            "takeN": "`[q.popleft() for _ in range(min(n, len(q)))]`",
            "takeNVoid": "`for _ in range(min(n, len(q))): q.popleft()`",
            "takeAll": "`list(q); q.clear()`",
            "take": "`q.popleft() if q else None`",
            "toArrayN": "`list(itertools.islice(q, n))`",
            "toArray": "`list(q)`",
            "filter": "`q = deque(x for x in q if p(x))`",
            "remove": "`q.remove(a)`",
        },
    ),
)

MUTABLE_REF = Module(
    "MutableRef",
    "effect/src/MutableRef.ts",
    (),
    pythonic=_rows(
        MUTABLE,
        {
            "make": "an attribute or a one-field dataclass",
            "compareAndSet": "`if r.value == old: r.value = new` (under a lock across threads)",
            "decrement": "`r.value -= 1`",
            "decrementAndGet": "`r.value -= 1`",
            "get": "`r.value`",
            "getAndDecrement": "read, then `-= 1`",
            "getAndIncrement": "read, then `+= 1`",
            "getAndSet": "read, then assign",
            "getAndUpdate": "read, then assign `f(value)`",
            "increment": "`r.value += 1`",
            "incrementAndGet": "`r.value += 1`",
            "set": "`r.value = a`",
            "setAndGet": "`r.value = a`",
            "update": "`r.value = f(r.value)`",
            "updateAndGet": "`r.value = f(r.value)`",
            "toggle": "`r.value = not r.value`",
        },
    ),
)

TRIE = Module(
    "Trie",
    "effect/src/Trie.ts",
    ("pyfect.trie:Trie",),
    pythonic=_rows(EQUAL_KEYED, {"size": "`len(trie)`"}),
)

GLOB = Module("Glob", "effect/src/Glob.ts", ("pyfect.glob", "pyfect.glob:Glob"))

PATH_FILTER = Module(
    "PathFilter",
    "effect/src/PathFilter.ts",
    ("pyfect.path_filter", "pyfect.path_filter:PathFilter"),
)

IGNORE_FILE = Module("IgnoreFile", "effect/src/IgnoreFile.ts", ("pyfect.ignore_file",))

GRAPH = Module(
    "Graph",
    "effect/src/Graph.ts",
    ("pyfect.graph", "pyfect.graph:Graph", "pyfect.graph:MutableGraph", "pyfect.graph:Walker"),
)

HASH_RING = Module(
    "HashRing",
    "effect/src/HashRing.ts",
    ("pyfect.hash_ring:HashRing",),
    renamed={"make": "pyfect.hash_ring.HashRing"},
    pythonic=_rows(ISINSTANCE, {"isHashRing": "`isinstance(x, HashRing)`"}),
)

SEM_VER = Module(
    "SemVer",
    "effect/src/SemVer.ts",
    ("pyfect.semver", "pyfect.semver:SemVer"),
    pythonic={
        **_rows(
            ISINSTANCE,
            {
                "isSemVerError": "`isinstance(x, SemVerError)`",
                "isSemVer": "`isinstance(x, SemVer)`",
            },
        ),
        **_rows(
            ORDER,
            _compare(
                "Order",
                "Equivalence",
                "equals",
                "isLessThan",
                "isLessThanOrEqualTo",
                "isGreaterThan",
                "isGreaterThanOrEqualTo",
                "between",
                "min",
                "max",
                "clamp",
            ),
        ),
    },
)

SEM_VER_RANGE = Module(
    "SemVerRange",
    "effect/src/SemVerRange.ts",
    ("pyfect.semver_range", "pyfect.semver_range:SemVerRange"),
    renamed={"any": "pyfect.semver_range.any_"},
    pythonic=_rows(ISINSTANCE, {"isSemVerRange": "`isinstance(x, SemVerRange)`"}),
)

TEXT_DIFF = Module(
    "TextDiff",
    "effect/src/TextDiff.ts",
    (),
    pythonic=_rows(
        STDLIB,
        {
            "TextDiffError": "`ValueError` from `difflib.restore`",
            "isTextDiffError": "`isinstance(e, ValueError)`",
            "diffWith": "`difflib.SequenceMatcher(None, a, b).get_opcodes()`",
            "diff": "`difflib.SequenceMatcher(None, a, b).get_opcodes()`",
            "lines": "`a.splitlines(keepends=True)`",
            "codePoints": "`list(s)`",
            "apply": "`difflib.restore(delta, 2)`",
            "applyText": "`''.join(difflib.restore(delta, 2))`",
            "hunks": "`difflib.SequenceMatcher(None, a, b).get_grouped_opcodes(context)`",
            "invert": "`difflib.restore(delta, 1)`",
            "unified": "`difflib.unified_diff(a, b)`",
        },
    ),
)

BASE64 = Module("Base64", "effect/src/encoding/Base64.ts", ("pyfect.encoding.base64",))
BASE64_URL = Module(
    "Base64Url", "effect/src/encoding/Base64Url.ts", ("pyfect.encoding.base64_url",)
)
HEX = Module("Hex", "effect/src/encoding/Hex.ts", ("pyfect.encoding.hex",))
ENCODING_ERROR = Module(
    "EncodingError",
    "effect/src/encoding/EncodingError.ts",
    ("pyfect.encoding.encoding_error",),
    pythonic=_rows(ISINSTANCE, {"EncodingErrorTypeId": "the `EncodingError` class"}),
)

CLUSTER = Cluster(
    "collections",
    "Collections and pure utilities",
    (
        ARRAY,
        CHUNK,
        ITERABLE,
        NON_EMPTY_ITERABLE,
        RECORD,
        TUPLE,
        STRUCT,
        NUMBER,
        BIG_INT,
        BIG_DECIMAL,
        BOOLEAN,
        STRING,
        REG_EXP,
        BYTES,
        ORDERING,
        UNDEFINED_OR_MODULE,
        COMBINER,
        REDUCER,
        DURATION_MODULE,
        BYTE_SIZE,
        HASH_MAP,
        HASH_SET,
        MUTABLE_HASH_MAP,
        MUTABLE_HASH_SET,
        MUTABLE_LIST,
        MUTABLE_REF,
        TRIE,
        GLOB,
        PATH_FILTER,
        IGNORE_FILE,
        GRAPH,
        HASH_RING,
        SEM_VER,
        SEM_VER_RANGE,
        TEXT_DIFF,
        BASE64,
        BASE64_URL,
        HEX,
        ENCODING_ERROR,
    ),
)
