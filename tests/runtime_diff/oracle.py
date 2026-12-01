"""Effect's answers for programs, from effect_interpreter.ts under Node, and the
checked-in corpus of them (``corpus.json``) that every pytest run replays.

Needs Node 24 and the pinned Effect checkout (``tests/_effect_ref.py``) for anything
that asks Node; replaying the corpus needs neither.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import TracebackType
from typing import IO, Self, cast

import _effect_ref

from .interpret import Observed, dropping_decided, observe
from .program import Case, Json, from_json, to_json

INTERPRETER = Path(__file__).with_name("effect_interpreter.ts")
CORPUS = Path(__file__).with_name("corpus.json")
# The budget of corpus rows written before cases had one: none in effect.
UNLIMITED = 2**53 - 1


class EffectOracle:
    """A Node process answering programs one at a time (``--serve``), started with Effect
    loaded."""

    def __init__(self) -> None:
        effect = _effect_ref.checkout()
        self._node = subprocess.Popen(
            ["node", str(INTERPRETER), "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env={**os.environ, _effect_ref.ENV: str(effect)},
        )
        # Node says it is ready once Effect has loaded, so a source patch that no longer
        # applies stops the run here, before any program is generated, with Node's error above.
        if cast("IO[str]", self._node.stdout).readline() != "ready\n":
            raise RuntimeError(f"the Effect interpreter did not start ({self._node.wait()})")

    def answer(self, case: Case) -> Json:
        stdin, stdout = cast("IO[str]", self._node.stdin), cast("IO[str]", self._node.stdout)
        stdin.write(json.dumps(case_json(case)) + "\n")
        stdin.flush()
        line = stdout.readline()
        if not line:
            raise RuntimeError(f"the Effect interpreter exited ({self._node.wait()})")
        found: Json = json.loads(line)
        return found

    def close(self) -> None:
        cast("IO[str]", self._node.stdin).close()
        self._node.wait()
        cast("IO[str]", self._node.stdout).close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def case_json(case: Case) -> Json:
    program, budget = case
    return {"program": to_json(program), "budget": budget}


def case_from_json(row: dict[str, Json]) -> Case:
    budget = row.get("budget", UNLIMITED)
    assert isinstance(budget, int)
    return from_json(row["program"]), budget


# The cases accepted through ``parity_149`` (as case_json), which the runs report.
PARITY_149: set[str] = set()


def _exits_apart(mine: Json, effect: Json) -> list[tuple[list[Json], list[Json]]] | None:
    """The causes that differ, if only a failed exit's cause may (one pair, or none when the
    two are the same); ``None`` if anything else differs."""
    if mine == effect:
        return []
    if not (isinstance(mine, dict) and isinstance(effect, dict)):
        return None
    if not mine.keys() == effect.keys() == {"cause"}:
        return None
    mine_cause, effect_cause = mine["cause"], effect["cause"]
    if not (isinstance(mine_cause, list) and isinstance(effect_cause, list)):
        return None
    return [(mine_cause, effect_cause)]


def _events_apart(mine: Json, effect: Json) -> list[tuple[list[Json], list[Json]]] | None:
    """``_exits_apart`` for two events: all but a logged exit, which is the detail or the
    second of a numbered one's ``[i, exit]``, must be the same."""
    if mine == effect:
        return []
    if not (isinstance(mine, list) and isinstance(effect, list)):
        return None
    if len(mine) != 5 or len(effect) != 5 or mine[:4] != effect[:4]:
        return None
    detail, theirs = mine[4], effect[4]
    if isinstance(detail, list) and isinstance(theirs, list):
        if len(detail) != 2 or len(theirs) != 2 or detail[0] != theirs[0]:
            return None
        detail, theirs = detail[1], theirs[1]
    return _exits_apart(detail, theirs)


def _causes_apart(mine: Json, effect: Json) -> list[tuple[list[Json], list[Json]]] | None:
    """The causes that differ, of the final exit and of logged ones, or ``None`` if anything
    else in the answers does: an event more, missing or in another place, its time, position,
    id or kind, ``stuck``, or whether an exit succeeded."""
    if not (isinstance(mine, dict) and isinstance(effect, dict)):
        return None
    if {**mine, "exit": None, "log": None} != {**effect, "exit": None, "log": None}:
        return None
    mine_log, effect_log = mine.get("log"), effect.get("log")
    if not (isinstance(mine_log, list) and isinstance(effect_log, list)):
        return None
    if len(mine_log) != len(effect_log):
        return None
    apart = _exits_apart(mine.get("exit"), effect.get("exit"))
    for event, theirs in zip(mine_log, effect_log, strict=True):
        more = _events_apart(event, theirs)
        if apart is None or more is None:
            return None
        apart = apart + more
    return apart


def _keeps_decided_reasons(mine: list[Json], effect: list[Json]) -> bool:
    """For two causes that differ: ending with all of ``effect``, ``mine`` is longer."""
    return (
        ["interrupt"] in effect
        and not any(isinstance(r, list) and r[:1] == ["die"] for r in effect)
        and mine[-len(effect) :] == effect
    )


def parity_149(mine: Json, effect: Json) -> bool:
    """Whether the answers have the shape of docs/PARITY.md's "A decided result lost at a
    step-budget pause": Effect can auto-yield holding a decided failure (of any kind) and an
    interrupt drops it, while pyfect keeps it. So each cause that differs, the final exit's
    or a logged exit's, is in pyfect the decided reasons and then Effect's, which has an
    interrupt and no defect, and nothing else differs.

    Any extra reason has this shape, so ``difference`` also asks for its cause."""
    apart = _causes_apart(mine, effect)
    return bool(apart) and all(_keeps_decided_reasons(*pair) for pair in apart)


def _held_a_decided_failure(case: Case, mine: Observed, effect: Json) -> bool:
    """Whether pyfect's hold on decided results is what makes ``mine`` differ: it has the
    difference's shape, the same run without the hold answers exactly as Effect, and no
    fiber's interrupt is counted twice, which the hold itself could be what does."""
    if not parity_149(mine.answer, effect) or mine.repeats_an_interrupt():
        return False
    with dropping_decided():
        return observe(*case).answer == effect


def difference(case: Case, effect: Json) -> str | None:
    """How pyfect's answer for ``case`` differs from Effect's, if it does, apart from the
    difference docs/PARITY.md accepts (counted in ``PARITY_149``)."""
    mine = observe(*case)
    if mine.answer == effect:
        return None
    if _held_a_decided_failure(case, mine, effect):
        PARITY_149.add(json.dumps(case_json(case)))
        return None
    return (
        f"case:    {json.dumps(case_json(case))}\n"
        f"pyfect:  {json.dumps(mine.answer)}\n"
        f"Effect:  {json.dumps(effect)}"
    )


def read_corpus() -> list[tuple[Case, Json]]:
    rows: list[dict[str, Json]] = json.loads(CORPUS.read_text(encoding="utf-8"))
    return [(case_from_json(row), row["effect"]) for row in rows]


def write_corpus(rows: list[tuple[Case, Json]]) -> None:
    data = [
        {"program": to_json(program), "budget": budget, "effect": effect}
        for (program, budget), effect in rows
    ]
    CORPUS.write_text(
        json.dumps(data, indent=None, separators=(",", ":")).replace(
            '},{"program"', '},\n{"program"'
        )
        + "\n",
        encoding="utf-8",
    )
