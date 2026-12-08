""".dockerignore lines compiled as moby/patternmatcher compiles them (Effect's
``IgnoreFile.ts``, dockerignore half): ``ignorefile.ReadAll``, then ``patternmatcher.New``,
with the generated Go regular expression replaced by a token automaton."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from pyfect.glob._compile import Class
from pyfect.glob._match import match_token
from pyfect.ignore_file._git import GIT_CLASSES
from pyfect.path_filter._engine import from_matcher, register
from pyfect.path_filter._rules import PathMatcher


@dataclass(frozen=True, slots=True)
class DockerPattern:
    exclusion: bool
    matcher: PathMatcher


@dataclass(frozen=True, slots=True)
class DockerError:
    line: int
    pattern: str
    message: str


# --- trimming and cleaning, as Go does it ----------------------------------------------


def _is_go_space(code: int) -> bool:
    """Go's ``unicode.IsSpace``, which unlike ``str.isspace`` leaves out U+001C to U+001F
    and, unlike JavaScript's ``trim``, U+FEFF."""
    return (
        0x09 <= code <= 0x0D
        or code in (0x20, 0x85, 0xA0, 0x1680, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000)
        or 0x2000 <= code <= 0x200A
    )


def go_trim(value: str) -> str:
    """Go's ``strings.TrimSpace``, scanning from both ends so the work stays linear."""
    start = 0
    end = len(value)
    while start < end and _is_go_space(ord(value[start])):
        start += 1
    while end > start and _is_go_space(ord(value[end - 1])):
        end -= 1
    return value[start:end]


def clean(path: str) -> str:
    """Go's ``path.Clean``."""
    if path == "":
        return "."
    rooted = path.startswith("/")
    out: list[str] = []
    for segment in path.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if out and out[-1] != "..":
                out.pop()
            elif not rooted:
                out.append("..")
            continue
        out.append(segment)
    joined = "/".join(out)
    return f"/{joined}" if rooted else joined or "."


# --- Go's filepath.Match syntax check -------------------------------------------------

_MISMATCH = -1


def _member(chunk: list[str], at: int) -> tuple[int, int] | None:
    """An escaped class member followed by more of the chunk, as (code point, end)."""
    if at >= len(chunk) or chunk[at] in ("-", "]"):
        return None
    if chunk[at] == "\\":
        at += 1
        if at >= len(chunk):
            return None
    return (ord(chunk[at]), at + 1) if at + 1 < len(chunk) else None


def _match_chunk(chunk: list[str], name: list[str]) -> int | None:  # noqa: PLR0912
    """The length of ``name`` a match consumed, ``_MISMATCH``, or ``None`` on bad syntax."""
    failed = False
    k = 0
    c = 0
    while c < len(chunk):
        failed = failed or k == len(name)
        char = chunk[c]
        if char == "[":
            code = -1 if failed else ord(name[k])
            if not failed:
                k += 1
            c += 1
            negated = c < len(chunk) and chunk[c] == "^"
            if negated:
                c += 1
            matched = False
            ranges = 0
            while not (c < len(chunk) and chunk[c] == "]" and ranges > 0):
                lo = _member(chunk, c)
                if lo is None:
                    return None
                hi = lo
                if lo[1] < len(chunk) and chunk[lo[1]] == "-":
                    parsed = _member(chunk, lo[1] + 1)
                    if parsed is None:
                        return None
                    hi = parsed
                matched = matched or lo[0] <= code <= hi[0]
                c = hi[1]
                ranges += 1
            c += 1
            failed = failed or matched == negated
        elif char == "?":
            if not failed:
                failed = name[k] == "/"
                k += 1
            c += 1
        else:
            if char == "\\":
                c += 1
                if c == len(chunk):
                    return None
            if not failed:
                failed = chunk[c] != name[k]
                k += 1
            c += 1
    return _MISMATCH if failed else k


def is_go_match_syntax(pattern: list[str]) -> bool:  # noqa: PLR0912
    """Go's ``filepath.Match(pattern, ".")`` succeeding or mismatching rather than
    reporting bad syntax, which ``PatternMatcher`` uses to reject a pattern. Only chunks
    reached before a mismatch are checked."""
    name = ["."]
    p = 0
    while p < len(pattern):
        star = False
        while p < len(pattern) and pattern[p] == "*":
            p += 1
            star = True
        end = p
        in_range = False
        while end < len(pattern):
            char = pattern[end]
            if char == "\\":
                if end + 1 < len(pattern):
                    end += 1
            elif char == "[":
                in_range = True
            elif char == "]":
                in_range = False
            elif char == "*" and not in_range:
                break
            end += 1
        chunk = pattern[p:end]
        p = end
        if star and not chunk:
            return True
        rest = _match_chunk(chunk, name)
        if rest is not None and rest != _MISMATCH and (rest == len(name) or p < len(pattern)):
            name = name[rest:]
            continue
        if rest is None:
            return False
        if star:
            valid, skipped = _skip_to_match(chunk, name, at_end=p == len(pattern))
            if not valid:
                return False
            if skipped is not None:
                name = skipped
                continue
        return True
    return True


def _skip_to_match(
    chunk: list[str], name: list[str], *, at_end: bool
) -> tuple[bool, list[str] | None]:
    """A star's retry: whether the syntax is valid, and what is left of ``name`` after
    skipping up to the next ``/`` and matching ``chunk`` (``None`` for no match)."""
    for i in range(len(name)):
        if name[i] == "/":
            break
        skipped = name[i + 1 :]
        found = _match_chunk(chunk, skipped)
        if found is None:
            return False, None
        if found != _MISMATCH and not (at_end and found < len(skipped)):
            return True, skipped[found:]
    return True, None


# --- compiling a pattern ----------------------------------------------------------------

RE2_CLASSES: dict[str, tuple[int, ...]] = {
    "alnum": GIT_CLASSES["alnum"],
    "alpha": GIT_CLASSES["alpha"],
    "ascii": (0x00, 0x7F),
    "blank": GIT_CLASSES["blank"],
    "cntrl": GIT_CLASSES["cntrl"],
    "digit": GIT_CLASSES["digit"],
    "graph": GIT_CLASSES["graph"],
    "lower": GIT_CLASSES["lower"],
    "print": GIT_CLASSES["print"],
    "punct": GIT_CLASSES["punct"],
    "space": (0x09, 0x0D, 0x20, 0x20),
    "upper": GIT_CLASSES["upper"],
    "word": (0x30, 0x39, 0x41, 0x5A, 0x5F, 0x5F, 0x61, 0x7A),
    "xdigit": GIT_CLASSES["xdigit"],
}

_RE2_CLASS_NAMES = ", ".join(RE2_CLASSES)


def _complement(ranges: tuple[int, ...]) -> list[int]:
    """Sorted, non-overlapping ranges, as the POSIX tables are."""
    out: list[int] = []
    following = 0
    for i in range(0, len(ranges), 2):
        if ranges[i] > following:
            out.extend((following, ranges[i] - 1))
        following = ranges[i + 1] + 1
    if following <= 0x10FFFF:
        out.extend((following, 0x10FFFF))
    return out


def _is_ascii_alphanumeric(char: str) -> bool:
    # not `str.isalnum`, which also takes non-ASCII letters and digits
    return char.isascii() and char.isalnum()


def _escape_error(char: str) -> str | None:
    """A backslash before a letter or digit is Go regexp syntax (``\\d``), and Go rejects
    one before a non-ASCII character, so neither is an escaped literal."""
    if _is_ascii_alphanumeric(char):
        return (
            f'"\\{char}" is regular expression syntax in Docker, not an escaped "{char}"; '
            f'write "{char}" without the backslash to match it literally'
        )
    if ord(char) >= 0x80:
        return (
            f'"\\{char}" is not a valid escape in Docker; write "{char}" without the '
            "backslash to match it literally"
        )
    return None


# Tokens: a code point, any code point but "/", a class, "*" (any run without "/"), Go's
# ".*" (any run without a line feed), and the optional group "(.*/)?" as its start and
# body (the body is the token after the start).
_CHAR, _ANY, _CLASS, _STAR, _STAR_ALL, _GROUP_START, _GROUP_BODY = range(7)

type _Token = tuple[int, int | Class]


def _parse_class(chars: list[str], open: int) -> tuple[Class, int] | str:
    """One bracket class as Go's regexp parser reads the generated expression: the class
    and the index of its ``]``, or an error message."""
    i = open + 1
    negated = i < len(chars) and chars[i] == "^"
    if negated:
        i += 1
    ranges: list[int] = []

    def member() -> tuple[int, int] | str:
        char = chars[i]
        if char in ("*", "?"):
            return (
                f'"{char}" inside a bracket class is regular expression syntax in Docker; '
                f'escape it as "\\{char}" to match it literally'
            )
        if char != "\\":
            return ord(char), i + 1
        if i + 1 >= len(chars):
            return "missing closing ]"
        following = chars[i + 1]
        return _escape_error(following) or (ord(following), i + 2)

    first = True
    while True:
        if i >= len(chars):
            return "missing closing ]"
        char = chars[i]
        if char == "]" and not first:
            return Class(tuple(ranges), negated), i
        first = False
        if char == "[" and i + 1 < len(chars) and chars[i + 1] == ":":
            close = next(
                (
                    j
                    for j in range(i + 2, len(chars) - 1)
                    if chars[j] == ":" and chars[j + 1] == "]"
                ),
                -1,
            )
            if close != -1:
                name = "".join(chars[i + 2 : close])
                members = RE2_CLASSES.get(name.removeprefix("^"))
                if members is None:
                    return (
                        f'unknown character class "[:{name}:]"; the supported names are '
                        f"{_RE2_CLASS_NAMES}"
                    )
                ranges.extend(_complement(members) if name.startswith("^") else members)
                i = close + 2
                continue
        lo = member()
        if isinstance(lo, str):
            return lo
        i = lo[1]
        hi = lo[0]
        if i + 1 < len(chars) and chars[i] == "-" and chars[i + 1] != "]":
            i += 1
            parsed = member()
            if isinstance(parsed, str):
                return parsed
            if parsed[0] < lo[0]:
                return "invalid character class range"
            i = parsed[1]
            hi = parsed[0]
        ranges.extend((lo[0], hi))


class _Automaton:
    """Thompson simulation over code points with the state set as one integer's bits, so a
    match costs path length times a few integer operations."""

    __slots__ = ("_advance", "_body", "_consuming", "_end", "_eps1", "_eps2", "_star", "_star_all")

    def __init__(self, tokens: list[_Token]) -> None:
        self._consuming = [(i, token) for i, token in enumerate(tokens) if token[0] <= _CLASS]
        self._end = len(tokens)
        self._star = self._bits(tokens, (_STAR,))
        self._star_all = self._bits(tokens, (_STAR_ALL, _GROUP_BODY))
        self._body = self._bits(tokens, (_GROUP_BODY,))
        self._eps1 = self._bits(tokens, (_STAR, _STAR_ALL, _GROUP_START))
        self._eps2 = self._bits(tokens, (_GROUP_START,))
        self._advance: dict[str, int] = {}

    @staticmethod
    def _bits(tokens: list[_Token], kinds: tuple[int, ...]) -> int:
        return sum(1 << i for i, (kind, _) in enumerate(tokens) if kind in kinds)

    def _closure(self, states: int) -> int:
        while True:
            grown = states | ((states & self._eps1) << 1) | ((states & self._eps2) << 2)
            if grown == states:
                return states
            states = grown

    def _advancing(self, char: str) -> int:
        """The consuming tokens that accept ``char``."""
        found = self._advance.get(char)
        if found is None:
            code = ord(char)
            found = 0
            for i, (kind, value) in self._consuming:
                if (
                    (kind == _CHAR and value == code)
                    or (kind == _ANY and char != "/")
                    or (isinstance(value, Class) and match_token(value, code))
                ):
                    found |= 1 << i
            self._advance[char] = found
        return found

    def match(self, path: str) -> bool:
        states = self._closure(1)
        for char in path:
            following = (states & self._advancing(char)) << 1
            if char != "/":
                following |= states & self._star
            if char != "\n":
                following |= states & self._star_all
            if char == "/":
                following |= (states & self._body) << 1
            states = self._closure(following)
            if not states:
                return False
        return bool(states >> self._end & 1)


def compile_pattern(pattern: str) -> Callable[[str], bool] | str:  # noqa: PLR0911, PLR0912, PLR0915
    """``Pattern.compile`` from moby/patternmatcher, keeping the reference's string fast
    paths: the pattern's match function, or an error message."""
    chars = list(pattern)
    if not is_go_match_syntax(chars):
        return "syntax error in pattern"
    kind = "exact"
    tokens: list[_Token] = []
    # `text/scanner` skips a leading BOM; the string tests keep it
    i = 1 if chars and chars[0] == "\ufeff" else 0
    iteration = 0
    while i < len(chars):
        char = chars[i]
        i += 1
        if char == "*":
            if i < len(chars) and chars[i] == "*":
                i += 1
                if i < len(chars) and chars[i] == "/":
                    i += 1
                if i == len(chars):
                    if kind == "exact":
                        kind = "prefix"
                    else:
                        tokens.append((_STAR_ALL, 0))
                        kind = "tokens"
                else:
                    tokens.extend(((_GROUP_START, 0), (_GROUP_BODY, 0)))
                    kind = "tokens"
                if iteration == 0:
                    kind = "suffix"
            else:
                tokens.append((_STAR, 0))
                kind = "tokens"
        elif char == "?":
            tokens.append((_ANY, 0))
            kind = "tokens"
        elif char == "\\":
            if i == len(chars):
                # the generated expression would end in a lone backslash
                return (
                    "a trailing backslash is regular expression syntax in Docker; "
                    'escape it as "\\\\" to match a literal backslash'
                )
            escaped = chars[i]
            i += 1
            error = _escape_error(escaped)
            if error is not None:
                return error
            tokens.append((_CHAR, ord(escaped)))
            kind = "tokens"
        elif char == "[":
            parsed = _parse_class(chars, i - 1)
            if isinstance(parsed, str):
                return parsed
            tokens.append((_CLASS, parsed[0]))
            i = parsed[1] + 1
            kind = "tokens"
        elif char == "]":
            tokens.append((_CHAR, ord(char)))
            kind = "tokens"
        elif char == "^":
            return (
                '"^" outside a bracket class is regular expression syntax in Docker; '
                'escape it as "\\^" to match it literally'
            )
        else:
            tokens.append((_CHAR, ord(char)))
        iteration += 1
    match kind:
        case "exact":
            return lambda path: path == pattern
        case "prefix":
            prefix = pattern[:-2]
            return lambda path: path.startswith(prefix)
        case "suffix":
            # `**/foo` also matches `foo`
            suffix = pattern[2:]
            return lambda path: (
                path.endswith(suffix) or (suffix.startswith("/") and path == suffix[1:])
            )
        case _:
            return _Automaton(tokens).match


_WILDCARD = re.compile(r"[*\[\]?^\\]")


def _without_trailing_glob(pattern: str) -> str:
    """fsutil's ``patternWithoutTrailingGlob``, but stripping only one trailing glob:
    stripping both from ``d/*/**`` would skip ``d/sub`` and lose ``d/sub/keep``."""
    if pattern.endswith("/**"):
        return pattern[:-3]
    return pattern.removesuffix("/*")


def _matcher(pattern: str, match: Callable[[str], bool]) -> PathMatcher:
    """BuildKit's wildcard-free prefix rule. Docker's ``**`` crosses ``/``, so a stripped
    ``/**`` also matches everything below the prefix."""
    prefix = _without_trailing_glob(pattern)
    everything = pattern.endswith("/**")

    def matches_below(directory: str) -> bool:
        return (
            directory == ""
            or f"{prefix}/".startswith(f"{directory}/")
            or (everything and directory.startswith(f"{prefix}/"))
        )

    matcher = PathMatcher(
        lambda path, _directory: match(path),
        None if _WILDCARD.search(prefix) else matches_below,
    )
    # Docker ignores whether a path is a directory
    return register(matcher, from_matcher(matcher, False))


def parse(source: str) -> list[DockerPattern] | DockerError:
    """``ignorefile.ReadAll`` followed by ``patternmatcher.New``."""
    patterns: list[DockerPattern] = []
    for index, raw in enumerate(source.split("\n")):
        line = raw.removesuffix("\r")
        if index == 0:
            line = line.removeprefix("\ufeff")
        if line.startswith("#"):
            continue
        trimmed = go_trim(line)
        if trimmed == "":
            continue
        exclusion = trimmed.startswith("!")
        pattern = go_trim(trimmed[1:]) if exclusion else trimmed
        if pattern != "":
            pattern = clean(pattern)
            if len(pattern) > 1 and pattern.startswith("/"):
                pattern = pattern[1:]
        if exclusion:
            pattern = f"!{pattern}"
        # `New` trims and cleans the result again before reading a leading `!`, so `!/` is
        # a bare `!`, `/ x` is `x` and `/!x` is an exception
        pattern = go_trim(pattern)
        if pattern == "":
            continue
        pattern = clean(pattern)
        exclusion = pattern.startswith("!")
        if exclusion:
            if len(pattern) == 1:
                return DockerError(index + 1, trimmed, 'illegal exclusion pattern: "!"')
            pattern = pattern[1:]
        match = compile_pattern(pattern)
        if isinstance(match, str):
            return DockerError(index + 1, trimmed, match)
        patterns.append(DockerPattern(exclusion, _matcher(pattern, match)))
    return patterns
