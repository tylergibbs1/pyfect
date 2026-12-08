"""The rules of a ``PathFilter`` (Effect's ``PathFilter.Rule``): what a rule matches, where it
applies and what matching a directory means for the paths inside it."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

type ExcludeSubtree = Literal["barrier", "inherit", "self"]
type IncludeSubtree = Literal["inherit", "self"]


@dataclass(frozen=True, slots=True, eq=False, weakref_slot=True)
class PathMatcher:
    """Decides whether a rule matches a path relative to the rule's scope.

    ``match`` gets a ``/``-separated path without empty or ``.`` segments and whether it is
    a directory. ``matches_below`` is an optional hint for skipping directories: ``False``
    for a directory (without a trailing ``/``, ``""`` for the scope itself) promises that
    ``match`` accepts nothing strictly inside it. Both must be deterministic; a hint that
    says ``False`` where a descendant matches makes ``FileSystem.glob`` skip results."""

    match: Callable[[str, bool], bool]
    matches_below: Callable[[str], bool] | None = None


def split_scope(scope: str) -> tuple[str, ...]:
    """A ``/``-separated scope's segments; an empty, ``.`` or ``..`` segment is a
    ``ValueError``."""
    return () if scope == "" else check_scope(tuple(scope.split("/")), scope)


def check_scope(segments: tuple[str, ...], spelled: object) -> tuple[str, ...]:
    for segment in segments:
        if segment in ("", ".", "..") or "/" in segment:
            raise ValueError(
                f'PathFilter scope must not contain empty, "." or ".." segments: {spelled}'
            )
    return segments


@dataclass(frozen=True, slots=True)
class ExcludeRule:
    """A rule that excludes the paths its matcher accepts (``path_filter.exclude`` builds
    one). ``directory_only`` limits it to directories, ``scope`` holds the segments of the
    directory it applies below, and ``subtree`` says what matching a directory means for
    the paths inside it."""

    matcher: PathMatcher
    directory_only: bool = False
    scope: tuple[str, ...] = ()
    subtree: ExcludeSubtree = "barrier"

    def __post_init__(self) -> None:
        check_scope(self.scope, "/".join(self.scope))


@dataclass(frozen=True, slots=True)
class IncludeRule:
    """A rule that includes the paths its matcher accepts, overriding earlier rules
    (``path_filter.include`` builds one). The fields mean what they mean on
    ``ExcludeRule``; an inclusion is never a barrier."""

    matcher: PathMatcher
    directory_only: bool = False
    scope: tuple[str, ...] = ()
    subtree: IncludeSubtree = "self"

    def __post_init__(self) -> None:
        check_scope(self.scope, "/".join(self.scope))


type Rule = ExcludeRule | IncludeRule
