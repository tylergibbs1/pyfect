"""``FileSystem.glob`` (Effect's ``internal/glob.ts``, file system walk): the paths under
``root`` a ``PathFilter`` keeps, walked with the filter's evaluator.

Results are ``/``-separated paths relative to ``root``, depth first with each directory's
entries sorted by name; ``root`` itself is never one. A single absolute pattern string is
walked from the file system root it names, and gives absolute paths. A directory is read
only where a rule could keep something inside, and leading literal names are looked up
rather than listed.
A link to a directory is followed only by a rule naming it through literal or wildcard
segments, never through ``**`` or an inherited inclusion, and rules see each entry's own
type. Named directories (the root and those reached only through looked-up names) must be
readable; unreadable directories found by listing are skipped."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pyfect._concurrency import for_each
from pyfect._core import Effect
from pyfect._js import js_sort_key
from pyfect.effect import die, gen, succeed, suspend
from pyfect.file_system._model import DirectoryEntry, FileInfo, FileType
from pyfect.file_system._walk import (
    CONCURRENCY,
    Forks,
    identity,
    is_ignorable,
    is_missing,
    is_not_found,
    is_not_link,
    join,
    store,
)
from pyfect.glob._compile import compile, from_nodes, is_absolute, is_unc
from pyfect.glob._match import accepts, step, union
from pyfect.path_filter import Input, PathFilter, PathMatcher, from_input, include, select
from pyfect.path_filter._engine import Below, Evaluator, State, Visit, evaluator, leaves
from pyfect.path_filter._glob_matcher import names_segments, path_matcher
from pyfect.platform_error import PlatformError

if TYPE_CHECKING:
    from pyfect.file_system._service import FileSystemService


def glob(fs: FileSystemService, input: Input, root: str | None) -> Effect[list[str], PlatformError]:
    # Converted once per call, so running the effect again does not read a one-shot
    # iterable again. An invalid pattern is a defect of the effect.
    try:
        if isinstance(input, str) and is_absolute(input) and not is_unc(input):
            return _glob_absolute(fs, _compile_absolute(input))
        filter = from_input(input)
    except Exception as error:  # Effect dies with whatever converting the input threw
        return die(error)
    return suspend(lambda: _Walk(fs, filter, root or "").run())


@dataclass(frozen=True, slots=True)
class _Absolute:
    root: str
    """The file system root the pattern starts at: ``/`` or a drive such as ``C:/``."""
    matcher: PathMatcher
    """The pattern below ``root``."""
    includes_root: bool


def _compile_absolute(pattern: str) -> _Absolute:
    """An absolute pattern, compiled whole and then stepped past its root."""
    if not names_segments(pattern, absolute=True):
        raise ValueError(
            f'FileSystem.glob patterns must not contain ".." segments or escaped "/": {pattern}'
        )
    root = "/" if pattern.startswith("/") else pattern[:3]
    compiled = compile([pattern], False)
    states = union(step(compiled, compiled.initial, "" if root == "/" else root))
    below = from_nodes(compiled.nodes, states, False)
    return _Absolute(root, path_matcher(below), accepts(compiled, states, True))


def _glob_absolute(fs: FileSystemService, pattern: _Absolute) -> Effect[list[str], PlatformError]:
    root = pattern.root
    filter = select([include(pattern.matcher)])
    paths = suspend(lambda: _Walk(fs, filter, root).run()).map(
        lambda found: [join(root, path) for path in found]
    )
    if not pattern.includes_root:
        return paths
    # The walk never gives its own root, so that one is looked up
    exists = fs.stat(root).map(lambda _: True).catch_if(is_missing, lambda _: succeed(False))
    return exists.zip_with(paths, lambda found, below: [root, *below] if found else below)


def _candidates(belows: Sequence[Below]) -> tuple[str, ...] | None:
    """The child names to look up, from any filter the paths must pass, or ``None`` to
    list the directory."""
    for below in belows:
        if below.candidates is not None:
            return below.candidates
    return None


@dataclass(frozen=True, slots=True)
class _Child:
    relative: str
    accepted: bool
    states: tuple[State, ...]
    descend: bool
    candidates: tuple[str, ...] | None


@dataclass(frozen=True, slots=True)
class _Listing:
    entries: list[DirectoryEntry]
    named: bool


def _type_or_none(_: PlatformError) -> Effect[FileType | None]:
    return succeed(None)


def _type_of(info: FileInfo) -> FileType | None:
    return info.type


class _Walk:
    """One run of a filtered glob: a path must pass the filter and each of its
    restrictions, so every step runs each one's evaluator."""

    def __init__(self, fs: FileSystemService, filter: PathFilter, root: str) -> None:
        self.fs = fs
        self.root = root
        self.evaluators: tuple[Evaluator, ...] = tuple(evaluator(leaf) for leaf in leaves(filter))
        self.needs_directory = any(each.needs_directory for each in self.evaluators)
        self.forks = Forks()

    def run(self) -> Effect[list[str], PlatformError]:
        roots = [each.root for each in self.evaluators]
        if any(below.prune for below in roots):
            return succeed([])
        initial = tuple(each.initial for each in self.evaluators)
        return self.forks.run(self.directory("", initial, _candidates(roots), True))

    def fs_path(self, relative: str) -> str:
        if relative == "":
            return self.root or "."
        return join(self.root, relative)

    def probe(self, parent: str, name: str) -> Effect[DirectoryEntry | None, PlatformError]:
        """Keeps broken links, so looked-up names agree with listings. ``stat`` follows
        links, so a link to a directory is reported as a link: the name may come from a
        restriction while the selection reached it through ``**``."""
        fs = self.fs
        path = self.fs_path(join(parent, name))

        def as_link(_: object) -> FileType | None:
            return "SymbolicLink"

        def broken_link(_: PlatformError) -> Effect[FileType | None, PlatformError]:
            return fs.read_link(path).map(as_link).catch_if(is_not_link, _type_or_none)

        def own_type(type: FileType | None) -> Effect[FileType | None, PlatformError]:
            if type != "Directory":
                return succeed(type)
            return fs.read_link(path).map(as_link).catch_if(is_not_link, lambda _: succeed(type))

        return (
            fs.stat(path)
            .map(_type_of)
            .catch_if(is_not_found, broken_link)
            .catch_if(is_missing, _type_or_none)
            .flat_map(own_type)
            .map(lambda type: None if type is None else DirectoryEntry(name, type))
        )

    def entries(
        self, relative: str, candidates: tuple[str, ...] | None, named: bool
    ) -> Effect[_Listing, PlatformError]:
        """Looks up the candidate names of a named directory without needing permission to
        list it; lists every other directory."""
        if named and candidates is not None:

            def found(entries: list[DirectoryEntry | None]) -> _Listing:
                present = [entry for entry in entries if entry is not None]
                present.sort(key=lambda entry: js_sort_key(entry.name))
                return _Listing(present, True)

            names = list(dict.fromkeys(candidates))
            return for_each(
                names, lambda name: self.probe(relative, name), concurrency=CONCURRENCY
            ).map(found)

        def listed(entries: Sequence[DirectoryEntry]) -> _Listing:
            return _Listing(sorted(entries, key=lambda entry: js_sort_key(entry.name)), False)

        empty: tuple[DirectoryEntry, ...] = ()
        return (
            self.fs.read_directory_entries(self.fs_path(relative))
            .catch_if(is_missing if named else is_ignorable, lambda _: succeed(empty))
            .map(listed)
        )

    def visit(
        self, entry: DirectoryEntry, parent: str, states: tuple[State, ...]
    ) -> _Child | Effect[_Child | None, PlatformError] | None:
        """Synchronous unless the entry's type must come from ``stat`` / ``read_link``."""
        name = entry.name
        relative = join(parent, name)

        def step(own: bool, link: bool) -> list[Visit]:
            # `own` is the entry's own type: a link is never a directory to the rules
            return [each.step(states[i], name, own, link) for i, each in enumerate(self.evaluators)]

        def child(visits: list[Visit], is_directory: bool, link: bool) -> _Child | None:
            accepted = all(not visit.excluded for visit in visits)
            # A link is followed only for a rule that reached it explicitly
            descend = (
                is_directory
                and all(not visit.below.prune for visit in visits)
                and (not link or any(visit.below.reached for visit in visits))
            )
            if not accepted and not descend:
                return None
            return _Child(
                relative,
                accepted,
                tuple(visit.state for visit in visits),
                descend,
                _candidates([visit.below for visit in visits]) if descend else None,
            )

        if entry.type in ("Directory", "File"):
            is_directory = entry.type == "Directory"
            return child(step(is_directory, False), is_directory, False)
        if not self.needs_directory:
            # Without directory rules the type only matters for descending
            visits = step(False, False)
            if any(visit.below.prune for visit in visits):
                return child(visits, False, False)
        path = self.fs_path(relative)

        def resolve(is_directory: bool) -> Effect[_Child | None, PlatformError]:
            if not is_directory:
                return succeed(child(step(False, False), False, False))
            if entry.type == "SymbolicLink":
                return succeed(child(step(False, True), True, True))
            return (
                self.fs.read_link(path)
                .map(lambda _: child(step(False, True), True, True))
                .catch_if(is_not_link, lambda _: succeed(child(step(True, False), True, False)))
            )

        return (
            self.fs.stat(path)
            .map(lambda info: info.type == "Directory")
            .catch_if(is_ignorable, lambda _: succeed(False))
            .flat_map(resolve)
        )

    def directory(
        self,
        relative: str,
        states: tuple[State, ...],
        candidates: tuple[str, ...] | None,
        named: bool,
    ) -> Effect[list[str], PlatformError]:
        def body() -> Generator[Effect[Any, PlatformError], Any, list[str]]:
            listing: _Listing = yield from self.entries(relative, candidates, named)
            children: list[_Child | None] = []
            pending: list[Effect[None, PlatformError]] = []
            for entry in listing.entries:
                visited = self.visit(entry, relative, states)
                if isinstance(visited, Effect):
                    children.append(None)
                    pending.append(visited.map(store(children, len(children) - 1)))
                else:
                    children.append(visited)
            if pending:
                yield from for_each(pending, identity, concurrency=CONCURRENCY)
            subtrees: list[Effect[list[str], PlatformError]] = []
            for child in children:
                if child is not None and child.descend:
                    walk = self.directory(
                        child.relative, child.states, child.candidates, listing.named
                    )
                    if self.forks.slots > 0:
                        self.forks.slots -= 1
                        fiber = yield from self.forks.fork(walk)
                        subtrees.append(fiber.join())
                    else:
                        subtrees.append(succeed((yield from walk)))
            # Splice the subtrees back in listing order
            out: list[str] = []
            index = 0
            for child in children:
                if child is None:
                    continue
                if child.accepted:
                    out.append(child.relative)
                if child.descend:
                    out.extend((yield from subtrees[index]))
                    index += 1
            return out

        return gen(body)
