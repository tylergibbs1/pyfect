"""A completion script completes for the executable it is made for, whatever its command is named:
its functions are named after the executable, as ``complete`` and ``compdef`` register them
(Effect-TS/effect#11599)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from _subprocess import run_program
from oracle._zsh import run_zsh

import pyfect as fx
from pyfect.cli import Config, Flag, command, completions


class _Root(Config):
    root_only = Flag.boolean("root-only")


class _Leaf(Config):
    leaf_only = Flag.boolean("leaf-only")


def _done(_: object) -> fx.Effect[None]:
    return fx.void


_LEAF = command.make("leaf", _Leaf, _done)
_SUB = command.make("sub").with_subcommands(_LEAF)

names = pytest.mark.parametrize(
    ("root", "name"),
    [("app", "app"), ("app", "company-app"), ("company-app", "company-app")],
    ids=["same", "renamed", "with a dash"],
)


def _script(root: str, name: str, shell: completions.Shell) -> str:
    app = command.make(root, _Root, _done).with_subcommands(_SUB)
    return completions.generate(name, shell, completions.from_command(app))


_BASH = """
eval "$1"
[[ "$(complete -p NAME)" =~ -F[[:space:]]+([^[:space:]]+) ]] || exit 1
handler="${BASH_REMATCH[1]}"
for line in "NAME --" "NAME sub leaf --"; do
  read -ra COMP_WORDS <<< "$line"
  COMP_CWORD=$(( ${#COMP_WORDS[@]} - 1 ))
  COMP_LINE="$line"
  COMPREPLY=()
  "$handler" "${COMP_WORDS[0]}" "${COMP_WORDS[COMP_CWORD]}" "${COMP_WORDS[COMP_CWORD-1]}" || exit $?
  printf '%s\\n' "---" "${COMPREPLY[@]}"
done
"""

_ZSH = """
fpath=("$1" $fpath)
autoload -Uz compinit
compinit -D -i
_arguments() {
  if [[ "$1" == "-C" && ${#words} -gt 2 ]]; then
    state=args
    words=("${words[@]:1}")
    return
  fi
  print -rl -- "$@"
}
for line in "NAME --" "NAME --" "NAME sub leaf --"; do
  words=(${=line})
  print -r -- "---"
  "${_comps[NAME]}" || exit $?
done
"""


def _sections(output: str) -> list[str]:
    return output.split("---\n")[1:]


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
@names
def test_bash_offers_candidates_under_the_executable_name(
    root: str, name: str, tmp_path: Path
) -> None:
    """Bash offers root and nested subcommand candidates under the executable name"""
    script = _script(root, name, "bash")
    body = _BASH.replace("NAME", name)
    bash = ["bash", "--noprofile", "--norc", "-c", body, "bash", script]
    first, leaf = _sections(run_program(bash, cwd=tmp_path))
    assert "--root-only" in first
    assert "--leaf-only" in leaf


@names
def test_zsh_offers_candidates_across_repeated_autoloaded_requests(
    root: str, name: str, tmp_path: Path
) -> None:
    """Zsh offers root and nested subcommand candidates across repeated autoloaded requests"""
    (tmp_path / f"_{name}").write_text(_script(root, name, "zsh"), encoding="utf-8")
    first, again, leaf = _sections(run_zsh(_ZSH.replace("NAME", name), tmp_path))
    assert "--root-only" in first
    assert "--root-only" in again
    assert "--leaf-only" in leaf
