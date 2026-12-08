"""What a completion script describes (Effect's ``Completions`` descriptor
types and internal ``completions/descriptor``): each command's visible
flags, arguments and subcommands, read off a ``Command``."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, cast

from pyfect.cli._command import Command
from pyfect.cli._help import global_flags_for_tree
from pyfect.cli._lexer import LongOption, ShortOption
from pyfect.cli._parser import FlagRegistry, create_flag_registry, resolve_flag
from pyfect.cli._parser import negated_name as parser_negated_name
from pyfect.cli._settings import GlobalFlag
from pyfect.cli.param import (
    ARGUMENT,
    FLAG,
    Mapped,
    Optional,
    Param,
    Single,
    Transformed,
    Variadic,
)
from pyfect.cli.primitive import PathType


@dataclass(frozen=True, slots=True)
class Choice:
    """A completion value type: one of a fixed set of strings."""

    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PathKind:
    """A completion value type: a path to a file, a directory or either."""

    path_type: PathType


type ScalarTag = Literal["Boolean", "String", "Int", "Finite", "Date"]
type FlagType = ScalarTag | Choice | PathKind
type ArgumentType = Literal["String", "Int", "Finite", "Date"] | Choice | PathKind


@dataclass(frozen=True, slots=True)
class FlagDescriptor:
    """A flag as a completion script sees it: names, value type and whether it repeats."""

    name: str
    aliases: tuple[str, ...]
    description: str | None
    type: FlagType
    optional_value: bool = False
    negation: str | Literal[False] | None = None
    repeatable: bool = False
    """Whether the flag can be given more than once, so completion keeps offering it after
    it is used."""
    short: bool = False
    """Whether ``name`` is a short option (``-v``) rather than a long one (``--name``): a flag
    whose long name another flag takes keeps only its short alias."""


@dataclass(frozen=True, slots=True)
class ArgumentDescriptor:
    """An argument as a completion script sees it: name, type and whether it repeats."""

    name: str
    description: str | None
    required: bool
    variadic: bool
    type: ArgumentType


@dataclass(frozen=True, slots=True)
class CommandDescriptor:
    """A command as a completion script sees it: its flags, arguments and subcommands."""

    name: str
    description: str | None
    flags: tuple[FlagDescriptor, ...] = ()
    arguments: tuple[ArgumentDescriptor, ...] = ()
    subcommands: tuple[CommandDescriptor, ...] = field(default=())


_FILE_TAGS = ("FileText", "FileParse", "FileSchema")


def _value_type(single: Single[Any]) -> Choice | PathKind | ScalarTag:  # noqa: PLR0911 - one return per tag
    primitive = single.primitive
    match primitive.tag:
        case "Boolean":
            return "Boolean"
        case "Int":
            return "Int"
        case "Finite":
            return "Finite"
        case "Date":
            return "Date"
        case "Choice":
            return Choice(primitive.choice_keys or ())
        case "Path":
            return PathKind(primitive.path_type or "either")
        case tag if tag in _FILE_TAGS:
            return PathKind("file")
        case _:
            return "String"


def _argument_type(single: Single[Any]) -> ArgumentType:
    kind = _value_type(single)
    return "String" if kind == "Boolean" else kind


def _repeatable_singles(
    param: Param[Any], repeatable: bool | None = None
) -> list[tuple[Single[Any], bool]]:
    """Each single flag with whether it can be repeated. The outermost variadic decides, and
    each ``or_else`` alternative is resolved on its own."""
    if isinstance(param, Single):
        return [(param, repeatable is True)]
    if isinstance(param, Variadic):
        variadic = cast("Variadic[Any]", param)
        outermost = repeatable if repeatable is not None else not _at_most_once(variadic)
        return _repeatable_singles(variadic.param, outermost)
    if isinstance(param, (Mapped, Optional, Transformed)):
        inner: Param[Any] = cast(
            "Mapped[Any, Any] | Optional[Any] | Transformed[Any, Any]", param
        ).param
        alternatives = (
            cast("Transformed[Any, Any]", param).alternatives
            if isinstance(param, Transformed)
            else ()
        )
        return [
            pair
            for tree in (inner, *(alternative() for alternative in alternatives))
            for pair in _repeatable_singles(tree, repeatable)
        ]
    raise TypeError(f"completions do not know the param {type(param).__name__}")


def _at_most_once(param: Variadic[Any]) -> bool:
    return param.max is not None and param.max <= 1


type _Entries = tuple[tuple[Single[Any], bool], ...]


@dataclass(frozen=True, slots=True)
class _Scope:
    """Flags read at one level with the registry the parser resolves them in."""

    entries: _Entries
    registry: FlagRegistry


def _scope(params: Sequence[Param[Any]]) -> _Scope:
    entries = tuple(pair for param in params for pair in _flag_entries(param))
    return _Scope(entries, create_flag_registry([single for single, _ in entries]))


def _flag_entries(param: Param[Any]) -> _Entries:
    return tuple(
        (single, repeatable)
        for single, repeatable in _repeatable_singles(param)
        if single.kind == FLAG
    )


def _owns(
    single: Single[Any], spelling: str, *, short: bool, negated: bool, registries: _Registries
) -> bool:
    """Whether the parser reads ``spelling`` as ``single``: the registries are in its lookup
    order, the last one declaring ``single``, and an earlier match takes the spelling."""
    token = (
        ShortOption(spelling, f"-{spelling}") if short else LongOption(spelling, f"--{spelling}")
    )
    for index, registry in enumerate(registries):
        resolved = resolve_flag(token, registry)
        if resolved is not None:
            return (
                index == len(registries) - 1
                and resolved.param is single
                and resolved.negated == negated
            )
    return False


type _Registries = Sequence[FlagRegistry]


def _resolved_flag(
    single: Single[Any], repeatable: bool, registries: _Registries
) -> FlagDescriptor | None:
    """``single`` with only the spellings the parser gives it where it is offered, or
    ``None`` if it has none left (or is hidden)."""
    if single.hidden:
        return None
    spellings = [(single.name, False), *((alias, len(alias) == 1) for alias in single.aliases)]
    positive = [
        (spelling, short)
        for spelling, short in spellings
        if _owns(single, spelling, short=short, negated=False, registries=registries)
    ]
    raw_negation = parser_negated_name(single)
    negation = (
        raw_negation
        if raw_negation is not None
        and _owns(single, raw_negation, short=False, negated=True, registries=registries)
        else None
    )
    if not positive:
        if negation is None:
            return None
        return FlagDescriptor(
            name=negation,
            aliases=(),
            description=f"Disable {single.name}" if single.description is not None else None,
            type="Boolean",
            repeatable=repeatable,
            negation=False,
        )
    (primary, primary_short), *rest = positive
    if negation is None:
        offered: str | Literal[False] | None = single.negation if raw_negation is None else False
    elif primary == single.name and not primary_short:
        offered = single.negation
    else:
        offered = negation
    return FlagDescriptor(
        name=primary,
        aliases=tuple(alias for alias, _ in rest),
        description=single.description,
        type=_value_type(single),
        optional_value=single.optional_value is not None,
        negation=offered,
        repeatable=repeatable,
        short=primary_short,
    )


@dataclass(frozen=True, slots=True)
class _Globals:
    """The global flags of the whole tree, each read once (an ``or_else`` alternative is a
    new param on every read, and the registry matches params by identity)."""

    entries: dict[GlobalFlag, _Entries]
    registry: FlagRegistry


def from_command(
    command: Command[Any, Any, Any, Any],
    inherited: Sequence[Param[Any]] = (),
    *,
    built_ins: Sequence[GlobalFlag] = (),
) -> CommandDescriptor:
    """The descriptor of ``command`` and its listed subcommands: local flags first, then the
    shared flags of its ancestors (``inherited``, for a command read on its own), then the
    global flags it accepts, ``built_ins`` (such as ``CliConfig``'s) ahead of those declared.
    Each flag is offered only in the spellings the parser resolves to it there."""
    flags = global_flags_for_tree(command, built_ins)
    entries = {flag: _flag_entries(flag.flag.param) for flag in flags}
    registry = create_flag_registry([single for e in entries.values() for single, _ in e])
    ancestors = (_scope(inherited),) if inherited else ()
    return _describe(command, ancestors, tuple(built_ins), _Globals(entries, registry))


def _describe(
    command: Command[Any, Any, Any, Any],
    ancestors: tuple[_Scope, ...],
    global_flags: tuple[GlobalFlag, ...],
    globals_: _Globals,
) -> CommandDescriptor:
    state = command.state
    active = tuple(dict.fromkeys((*global_flags, *state.global_flags)))
    local = _scope(state.config.flags)
    ancestor_registries = [scope.registry for scope in ancestors]
    flags: list[FlagDescriptor | None] = []
    local_registries = [*ancestor_registries, local.registry]
    flags += [_resolved_flag(s, r, local_registries) for s, r in local.entries]
    for index, scope in enumerate(ancestors):
        registries = ancestor_registries[: index + 1]
        flags += [_resolved_flag(s, r, registries) for s, r in scope.entries]
    global_registries = [*local_registries, globals_.registry]
    for global_flag in active:
        flags += [_resolved_flag(s, r, global_registries) for s, r in globals_.entries[global_flag]]
    arguments: list[ArgumentDescriptor] = []
    for arg in state.config.arguments:
        metadata = arg.metadata()
        for single in arg.singles():
            if single.kind != ARGUMENT:
                continue
            arguments.append(
                ArgumentDescriptor(
                    name=single.name,
                    description=single.description,
                    required=not metadata.is_optional
                    and (not metadata.is_variadic or (metadata.variadic_min or 0) > 0),
                    variadic=metadata.is_variadic,
                    type=_argument_type(single),
                )
            )
    shared = _scope(state.context_config.flags)
    child_ancestors = (*ancestors, shared) if shared.entries else ancestors
    subcommands: list[CommandDescriptor] = []
    for group in command.subcommands:
        for sub in group.commands:
            if sub.unlisted:
                continue
            descriptor = _describe(sub, child_ancestors, active, globals_)
            subcommands.append(descriptor)
            if sub.alias and sub.alias != sub.name:
                subcommands.append(replace(descriptor, name=sub.alias))
    return CommandDescriptor(
        name=command.name,
        description=(
            command.description if command.short_description is None else command.short_description
        ),
        flags=tuple(flag for flag in flags if flag is not None),
        arguments=tuple(arguments),
        subcommands=tuple(subcommands),
    )


def takes_separate_value(flag: FlagDescriptor) -> bool:
    return flag.type != "Boolean" and not flag.optional_value


def negated_name(flag: FlagDescriptor) -> str | None:
    if flag.type != "Boolean" or flag.negation is False:
        return None
    if flag.negation is not None:
        return flag.negation
    return None if flag.short else f"no-{flag.name}"


def primary_form(flag: FlagDescriptor) -> str:
    """``--name``, or ``-n`` for a flag offered by its short alias alone."""
    return f"-{flag.name}" if flag.short else f"--{flag.name}"


def alias_form(alias: str) -> str:
    return f"-{alias}" if len(alias) == 1 else f"--{alias}"


def name_forms(flag: FlagDescriptor) -> list[str]:
    """The primary form and each alias with its dashes."""
    return [primary_form(flag), *map(alias_form, flag.aliases)]


def long_forms(flag: FlagDescriptor) -> list[str]:
    """``name_forms`` and the negation."""
    forms = name_forms(flag)
    negation = negated_name(flag)
    if negation is not None:
        forms.append(f"--{negation}")
    return forms


__all__ = [
    "ArgumentDescriptor",
    "ArgumentType",
    "Choice",
    "CommandDescriptor",
    "FlagDescriptor",
    "FlagType",
    "PathKind",
    "alias_form",
    "from_command",
    "long_forms",
    "name_forms",
    "negated_name",
    "primary_form",
    "takes_separate_value",
]
