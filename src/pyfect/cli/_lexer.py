"""Turns raw arguments into the tokens the parser reads (Effect's internal
``cli/internal/lexer``): long options (``--name``, ``--name=value``), short
options and clusters (``-x``, ``-abc``, ``-n=3``) and values.

Everything after ``--`` is kept as trailing operands, so values that look
like options survive exactly. A lone ``-``, negative numbers (``-3``,
``-3.70``) and text with whitespace before any ``=`` (``- item``) are values."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from pyfect._js import SPACE


@dataclass(frozen=True, slots=True)
class LongOption:
    """``--name``. ``raw`` is the option as typed, without any inline value."""

    name: str
    raw: str
    value: str | None = None


@dataclass(frozen=True, slots=True)
class ShortOption:
    """``-x``, or a cluster (``-abc``) while ``flag`` has more than one character: only the
    parser knows the flags, so whether it is a cluster or a mistyped option. ``raw`` is the
    option as typed, without any inline value."""

    flag: str
    raw: str
    value: str | None = None

    @property
    def is_cluster(self) -> bool:
        return len(self.flag) > 1

    def split(self) -> tuple[ShortOption, ...]:
        """One option per flag, the last with the inline value."""
        *flags, last = self.flag
        return (
            *(ShortOption(ch, f"-{ch}") for ch in flags),
            ShortOption(last, f"-{last}", self.value),
        )


@dataclass(frozen=True, slots=True)
class Value:
    value: str


type FlagToken = LongOption | ShortOption
type Token = LongOption | ShortOption | Value


@dataclass(frozen=True, slots=True)
class LexResult:
    tokens: tuple[Token, ...]
    trailing_operands: tuple[str, ...]


_WHITESPACE = re.compile(f"[{SPACE}]")
_NEGATIVE_NUMBER = re.compile(r"-(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


def format_token(token: Token) -> str:
    """``token`` as an argument again."""
    match token:
        case Value(value=value):
            return value
        case LongOption(raw=raw, value=value):
            written = raw
        case ShortOption(flag=flag, raw=raw, value=value):
            # A numeric alias needs the long syntax, or it reads as a negative number.
            numeric = not token.is_cluster and _NEGATIVE_NUMBER.fullmatch(raw)
            written = f"--{flag}" if numeric else raw
    return written if value is None else f"{written}={value}"


def lex(argv: Sequence[str]) -> LexResult:
    try:
        end = list(argv).index("--")
    except ValueError:
        return LexResult(_lex_tokens(argv), ())
    return LexResult(_lex_tokens(argv[:end]), tuple(argv[end + 1 :]))


def _lex_tokens(args: Sequence[str]) -> tuple[Token, ...]:
    return tuple(_lex_token(arg) for arg in args)


def _lex_token(arg: str) -> Token:
    long = arg.startswith("--")
    option, equals, rest = arg.partition("=")
    name = option[2 if long else 1 :]
    # Option names never contain whitespace, so text such as "- item" is a value.
    if (
        not arg.startswith("-")
        or name == ""
        or _WHITESPACE.search(name)
        or _NEGATIVE_NUMBER.fullmatch(arg)
    ):
        return Value(arg)
    value = rest if equals else None
    return LongOption(name, option, value) if long else ShortOption(name, option, value)
