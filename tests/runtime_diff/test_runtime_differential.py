"""pyfect's runtime answers the checked-in programs as the pinned Effect (4.2.1) does.

``corpus.json`` holds generated cases (program.py: a program and the
``MaxOpsBeforeYield`` it runs under) with what effect_interpreter.ts answered for
each under Node: the exit, its cause's shape and every event in order. Each
replays here without Node. Grow or refresh it
with ``python -m runtime_diff --write N`` / ``--refresh`` (from ``tests/``);
the fuzz workflow compares freshly generated programs against Node.
"""

import json
import re
import shutil
from pathlib import Path
from typing import Never

import pytest

import pyfect as fx
import pyfect._fiber as fiber_module
from pyfect.cause import Cause, Interrupt

from . import generate, interpret, oracle, program

_CORPUS = oracle.read_corpus()


@pytest.mark.parametrize(
    ("case", "effect"), _CORPUS, ids=[f"program-{i}" for i in range(len(_CORPUS))]
)
def test_pyfect_answers_as_effect_does(case: program.Case, effect: program.Json):
    found = oracle.difference(case, effect)
    assert found is None, found


def test_the_corpus_runs_out_of_budget():
    """Most cases run under a budget small enough to make fibers yield."""
    small = [budget for (_, budget), _ in _CORPUS if budget <= 200]
    assert len(small) * 2 > len(_CORPUS), "add cases (--write)"


def test_the_corpus_uses_every_node():
    """A node added to the language is compared with Effect in every run."""
    used = generate.features([program.to_json(expr) for (expr, _), _ in _CORPUS])
    assert set(program.NODES) - used == set(), "regenerate corpus.json (--write)"


def test_the_corpus_runs_every_node_and_mode_at_every_swept_budget():
    """An op count one off from Effect's shows at the one budget where that op is the
    last before a yield, which fresh programs at random budgets hit by luck: every node,
    and every value of a field choosing how one runs (``generate.MODES``, such as a
    ``FlatMapStream``'s concurrency), runs in a probed program (generate.probe) at each
    of ``SWEEP_BUDGETS``."""
    swept: dict[str, set[int]] = {name: set() for name in generate.FEATURES}
    for (expr, budget), _ in _CORPUS:
        for name in generate.features(program.to_json(expr)):
            swept[name].add(budget)
    wanted = set(generate.SWEEP_BUDGETS)
    missing = {
        name: sorted(wanted - budgets) for name, budgets in swept.items() if wanted - budgets
    }
    assert missing == {}, "add the sweep to corpus.json (--sweep)"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_effect_interpreter_runs_on_the_pinned_effect(effect_checkout: Path):
    """effect_interpreter.ts patches the pinned Effect's source as it loads it: a patch whose
    text the pin no longer has stops the interpreter, so a new pin fails here, in every pytest
    run, rather than in the fuzz job's run on main."""
    case, effect = _CORPUS[0]
    with oracle.EffectOracle() as node:
        assert node.answer(case) == effect


def test_the_effect_interpreter_handles_every_node():
    """The two interpreters cover the same language."""
    source = oracle.INTERPRETER.read_text(encoding="utf-8")
    handled = set(re.findall(r'case "([A-Z]\w*)"', source))
    assert set(program.NODES) - {"Resource"} == handled


def test_a_nested_program_strategy_has_a_short_repr():
    """Hypothesis prints a strategy's repr when it re-encodes a drawn value, and
    ``st.recursive`` nests ``_extend`` once per doubling of ``max_leaves``: a level
    that repeated its children's repr made the fuzz job's reports grow to gigabytes."""
    nested = generate._extend(generate._extend(generate._extend(generate._LEAVES)))  # pyright: ignore[reportPrivateUsage]
    assert len(repr(nested)) < 20_000


def _exit(*reasons: str) -> program.Json:
    """A failed exit whose cause has ``reasons``: "interrupt", "die:d1" or "fail:e1"."""
    cause: list[program.Json] = [reason.split(":") for reason in reasons]  # pyright: ignore[reportAssignmentType]
    return {"cause": cause}


def _answer(
    *reasons: str, log: list[program.Json] | None = None, stuck: bool = True
) -> program.Json:
    """An answer whose exit is ``_exit(*reasons)``."""
    return {"exit": _exit(*reasons), "log": log or [], "stuck": stuck}


# A starved fiber interrupted after a race decided on a defect: Effect auto-yields holding
# the defect and the interrupt drops it; pyfect keeps it beside the interrupt.
_DECIDED_DEFECT = (
    '{"op": "Seq", "id": 1, "items": [{"op": "Exited", "id": 2, "body": {"op": "Fork", "id": 3, '
    '"child": {"op": "Log", "id": 4}, "body": {"op": "Seq", "id": 5, "items": [{"op": "Seq", '
    '"id": 6, "items": [{"op": "Exited", "id": 7, "body": {"op": "Seq", "id": 9, "items": '
    '[{"op": "RaceAll", "id": 8, "items": '
    '[{"op": "Die", "id": 10}]}]}}, {"op": "Succeed", "id": 11, "value": 0}]}, {"op": "Log", '
    '"id": 16}]}, "end": "join", "start_immediately": false, "daemon": false, '
    '"uninterruptible": false}}]}'
)


def test_parity_149_accepts_a_defect_pyfect_keeps_beside_effects_interrupt():
    """pyfect never pauses between a decided result and its continuation (docs/PARITY.md, "A
    decided result lost at a step-budget pause"), so it reports a defect Effect drops."""
    case = oracle.case_from_json({"program": json.loads(_DECIDED_DEFECT), "budget": 10})
    recorded = dict(_CORPUS)
    assert recorded[case] == _answer("interrupt", log=[[3600000, "", 4, "log", None]])
    oracle.PARITY_149.clear()
    assert oracle.difference(case, recorded[case]) is None
    assert {json.dumps(oracle.case_json(case))} == oracle.PARITY_149


# The interruptible region puts the budget pause just after the race decides on
# Effect 4.2.1. The earlier cases without this step still run in the corpus.
def _decided(decided: str) -> oracle.Case:
    race: program.Json = {"op": "RaceAll", "id": 1, "items": [{"op": decided, "id": 2}]}
    return oracle.case_from_json(
        {"program": {"op": "Interruptible", "id": 3, "body": race}, "budget": 6}
    )


@pytest.mark.parametrize("decided", ["Interrupt", "Fail", "Die"])
def test_parity_149_accepts_any_failure_a_race_decided(decided: str):
    """The race's racer fails as it starts, so the race is decided in the step that pauses.
    Effect drops whichever failure it holds there (the pinned Effect answers one interrupt
    for all three); fuzz run 45118083238 found the interrupt."""
    case = _decided(decided)
    oracle.PARITY_149.clear()
    assert oracle.difference(case, _answer("interrupt")) is None
    assert {json.dumps(oracle.case_json(case))} == oracle.PARITY_149


def test_parity_149_accepts_nothing_else():
    accepted = oracle.parity_149
    assert accepted(_answer("die:d1", "interrupt"), _answer("interrupt"))
    assert not accepted(_answer("die:d1"), {"exit": {"ok": 1}, "log": [], "stuck": True})
    assert not accepted(_answer("die:d1"), _answer())
    assert not accepted(_answer("die:d1", "fail:e1"), _answer("fail:e1"))
    assert not accepted(_answer("die:d1", "die:d2", "interrupt"), _answer("die:d1", "interrupt"))
    assert not accepted(_answer("interrupt", "fail:e1"), _answer("interrupt"))
    assert not accepted(_answer("interrupt"), _answer("interrupt", "interrupt"))
    assert not accepted(_answer("die:d1", "interrupt", stuck=False), _answer("interrupt"))
    log: list[program.Json] = [[0, "", 1, "log", None]]
    assert not accepted(_answer("die:d1", "interrupt", log=log), _answer("interrupt"))


# The racer interrupts itself as it starts, deciding the race, and the
# harness interrupts the starved program in the pause that follows.
_DECIDED_INTERRUPT = _decided("Interrupt")


def test_a_decided_interrupt_and_the_one_in_the_pause_are_two_fibers():
    """The two interrupts are the racer's own and the harness's, not one counted twice."""
    found = interpret.observe(*_DECIDED_INTERRUPT)
    assert isinstance(found.exit, fx.Failure)
    by = [r.fiber_id for r in found.exit.cause.reasons if isinstance(r, Interrupt)]
    assert len(by) == len(set(by)) == 2
    assert None not in by
    assert not found.repeats_an_interrupt()


def test_without_the_hold_pyfect_drops_a_decided_interrupt_as_effect_does():
    """The hold is all that makes the answers differ, and is back on afterwards."""
    with interpret.dropping_decided():
        assert interpret.answer(*_DECIDED_INTERRUPT) == _answer("interrupt")
    assert interpret.answer(*_DECIDED_INTERRUPT) == _answer("interrupt", "interrupt")


def test_an_interrupt_the_hold_does_not_explain_is_a_difference(monkeypatch: pytest.MonkeyPatch):
    """A second interrupt with no decided result held is a bug, whatever its shape."""
    case = oracle.case_from_json(
        {"program": {"op": "Interrupt", "id": 1}, "budget": oracle.UNLIMITED}
    )
    effect = _answer("interrupt", stuck=False)
    assert oracle.difference(case, effect) is None
    doubled = interpret.Observed(_answer("interrupt", "interrupt", stuck=False), None)
    assert oracle.parity_149(doubled.answer, effect)
    monkeypatch.setattr(oracle, "observe", lambda *_: doubled)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    assert oracle.difference(case, effect) is not None


def test_one_interrupt_counted_twice_by_the_hold_is_a_difference(monkeypatch: pytest.MonkeyPatch):
    """Dropping the hold makes the answers agree here too, so the fiber ids decide: a held
    failure that gains its own interrupt again isn't the accepted difference."""

    merge = Cause[object].add_interrupts

    def twice(cause: Cause[object], interrupts: Cause[Never]) -> Cause[object]:
        merged = merge(cause, interrupts)
        return merged if merged is cause else Cause((*merged.reasons, *interrupts.reasons))

    monkeypatch.setattr(Cause, "add_interrupts", twice)
    effect = _answer("interrupt")
    with interpret.dropping_decided():
        assert interpret.answer(*_DECIDED_INTERRUPT) == effect
    found = interpret.observe(*_DECIDED_INTERRUPT)
    assert oracle.parity_149(found.answer, effect)
    assert found.repeats_an_interrupt()
    assert oracle.difference(_DECIDED_INTERRUPT, effect) is not None


def test_an_interrupt_from_an_unrelated_fiber_is_a_difference(monkeypatch: pytest.MonkeyPatch):
    """It has the accepted difference's shape and an id of its own, so only the run without
    the hold tells it apart: nothing here is held, and it is there without the hold too."""
    stuck: dict[str, program.Json] = {
        "program": {"op": "QueueHandoff", "id": 1, "capacity": 1, "items": 0, "takes": 1},
        "budget": oracle.UNLIMITED,
    }
    case = oracle.case_from_json(stuck)
    effect = _answer("interrupt")
    assert oracle.difference(case, effect) is None
    record = fiber_module.Fiber[object, object]._record_interrupt  # pyright: ignore[reportPrivateUsage]

    def with_unrelated(
        fiber: fx.Fiber[object, object], by: int | None, annotations: fx.Context | None
    ) -> Cause[Never]:
        found = record(fiber, by, annotations)
        fiber._interrupt = Cause((Interrupt(-1), *found.reasons))  # pyright: ignore[reportPrivateUsage]
        return fiber._interrupt  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setattr(fiber_module.Fiber, "_record_interrupt", with_unrelated)
    found = interpret.observe(*case)
    assert oracle.parity_149(found.answer, effect)
    assert not found.repeats_an_interrupt()
    assert oracle.difference(case, effect) is not None


def test_a_missing_interrupt_is_a_difference():
    """pyfect may only have more reasons than Effect, never fewer."""
    case = oracle.case_from_json(
        {"program": {"op": "Interrupt", "id": 1}, "budget": oracle.UNLIMITED}
    )
    assert interpret.answer(*case) == _answer("interrupt", stuck=False)
    assert oracle.difference(case, _answer("interrupt", "interrupt", stuck=False)) is not None
    assert oracle.difference(_DECIDED_INTERRUPT, _answer("interrupt", "interrupt")) is None
    assert oracle.difference(_DECIDED_INTERRUPT, _answer(*["interrupt"] * 3)) is not None


def _logged(decided: str) -> oracle.Case:
    """``use``'s race is decided in the step that pauses, and only the release's log shows it:
    the release's exit has what pyfect keeps, and the program's own exit is Effect's."""
    race: program.Json = {"op": "RaceAll", "id": 3, "items": [{"op": decided, "id": 4}]}
    return oracle.case_from_json(
        {
            "program": {
                "op": "AcquireUseRelease",
                "id": 1,
                "acquire": {"op": "Log", "id": 2},
                "use": {"op": "Interruptible", "id": 6, "body": race},
                "release": {"op": "Log", "id": 5},
            },
            "budget": 9,
        }
    )


_LOGGED_INTERRUPT = _logged("Interrupt")


@pytest.mark.parametrize("decided", ["Interrupt", "Fail", "Die"])
def test_a_decided_failure_kept_in_a_logged_exit_is_accepted(decided: str):
    case = _logged(decided)
    effect = dict(_CORPUS)[case]
    mine = interpret.answer(*case)
    assert isinstance(mine, dict) and isinstance(effect, dict)
    assert mine["exit"] == effect["exit"]
    assert mine["log"] != effect["log"]
    oracle.PARITY_149.clear()
    assert oracle.difference(case, effect) is None
    assert {json.dumps(oracle.case_json(case))} == oracle.PARITY_149


def _release(*reasons: str, name: str = "release") -> program.Json:
    return [1, "", 1, name, _exit(*reasons)]


def test_only_the_causes_of_logged_exits_may_differ():
    """Each must have the accepted shape, and all else must be the same."""
    accepted = oracle.parity_149
    log: program.Json = [0, "", 2, "log", None]
    kept, dropped = _release("die:d1", "interrupt"), _release("interrupt")

    def answers(mine: list[program.Json], effect: list[program.Json]) -> bool:
        return accepted(_answer("interrupt", log=mine), _answer("interrupt", log=effect))

    assert answers([log, kept], [log, dropped])
    assert answers(
        [[1, "", 1, "woke", [0, _exit("fail:e1", "interrupt")]]],
        [[1, "", 1, "woke", [0, _exit("interrupt")]]],
    )
    assert not answers([kept], [log, dropped])  # a missing entry
    assert not answers([kept, log], [log, dropped])  # another order
    assert not answers([log, kept, log], [log, dropped])
    assert not answers([kept, _release("interrupt", "die:d1")], [dropped, dropped])  # one bad cause
    assert not answers([dropped], [_release("die:d1", "interrupt")])  # fewer reasons
    # Beside a cause that may differ, an exit that succeeds in one of them, or another detail.
    done: program.Json = [2, "", 3, "exit", {"ok": 1}]
    failed: program.Json = [2, "", 3, "exit", _exit("die:d1", "interrupt")]
    assert not answers([kept, failed], [dropped, done])
    assert not answers([kept, done], [dropped, failed])
    assert not answers([kept, [2, "", 3, "took", 1]], [dropped, [2, "", 3, "took", 2]])
    final: program.Json = {"exit": {"ok": 1}, "log": [kept], "stuck": True}
    assert not accepted(final, _answer("interrupt", log=[dropped]))
    assert not answers([kept], [_release("interrupt", name="exit")])
    for at, other in ((0, 2), (1, "0/"), (2, 9)):
        moved: list[program.Json] = [1, "", 1, "release", _exit("interrupt")]
        moved[at] = other
        assert not answers([kept], [moved])
    assert not answers(
        [[1, "", 1, "woke", [0, _exit("die:d1", "interrupt")]]],
        [[1, "", 1, "woke", [1, _exit("interrupt")]]],
    )


def test_a_logged_exit_that_differs_in_another_way_is_a_difference():
    effect = dict(_CORPUS)[_LOGGED_INTERRUPT]
    assert isinstance(effect, dict)
    log = effect["log"]
    assert isinstance(log, list)
    assert oracle.difference(_LOGGED_INTERRUPT, effect) is None
    assert oracle.difference(_LOGGED_INTERRUPT, {**effect, "log": log[:-1]}) is not None
    assert oracle.difference(_LOGGED_INTERRUPT, {**effect, "log": log[::-1]}) is not None
    # The release's exit in Effect's answer ended some other way, the final exit the same.
    other: list[program.Json] = [
        [*entry[:4], _exit("fail:e1")]
        if isinstance(entry, list) and entry[3] == "release"
        else entry
        for entry in log
    ]
    assert oracle.difference(_LOGGED_INTERRUPT, {**effect, "log": other}) is not None


def test_an_unrelated_interrupt_in_a_logged_exit_is_a_difference(monkeypatch: pytest.MonkeyPatch):
    """It has the accepted shape, so only the run without the hold, which has it too, tells."""
    effect = dict(_CORPUS)[_LOGGED_INTERRUPT]
    assert isinstance(effect, dict)
    cause_json = interpret.cause_json
    released: list[bool] = []

    def with_unrelated(cause: Cause[object]) -> program.Json:
        # The release's exit is the first one the run reports.
        first = not released
        released.append(True)
        return cause_json(Cause((Interrupt(-1), *cause.reasons)) if first else cause)

    def observe(expr: program.Expr, budget: int) -> interpret.Observed:
        released.clear()
        return interpret.observe(expr, budget)

    monkeypatch.setattr(interpret, "cause_json", with_unrelated)
    monkeypatch.setattr(oracle, "observe", observe)
    found = observe(*_LOGGED_INTERRUPT)
    assert oracle.parity_149(found.answer, effect)
    assert not found.repeats_an_interrupt()
    assert oracle.difference(_LOGGED_INTERRUPT, effect) is not None


def test_an_interrupt_repeated_in_a_logged_exit_is_a_difference(monkeypatch: pytest.MonkeyPatch):
    """The same fault as in the final exit: without the hold the answers agree."""
    merge = Cause[object].add_interrupts

    def twice(cause: Cause[object], interrupts: Cause[Never]) -> Cause[object]:
        merged = merge(cause, interrupts)
        return merged if merged is cause else Cause((*merged.reasons, *interrupts.reasons))

    monkeypatch.setattr(Cause, "add_interrupts", twice)
    effect = dict(_CORPUS)[_LOGGED_INTERRUPT]
    with interpret.dropping_decided():
        assert interpret.answer(*_LOGGED_INTERRUPT) == effect
    found = interpret.observe(*_LOGGED_INTERRUPT)
    assert oracle.parity_149(found.answer, effect)
    assert found.repeats_an_interrupt()
    assert oracle.difference(_LOGGED_INTERRUPT, effect) is not None


def test_one_fibers_interrupt_in_two_exits_is_no_repeat():
    """A release and the program can each end with it: each cause is checked alone."""
    ended = interpret.exit_json(fx.Failure(Cause((Interrupt(7),))))
    twice = interpret.exit_json(fx.Failure(Cause((Interrupt(7), Interrupt(7)))))

    def observed(final: program.Json, logged: program.Json) -> interpret.Observed:
        return interpret.Observed(
            {"exit": final, "log": [[0, "", 1, "release", [0, logged]]], "stuck": False}, None
        )

    assert not observed(ended, ended).repeats_an_interrupt()
    assert observed(ended, twice).repeats_an_interrupt()
    assert observed(twice, ended).repeats_an_interrupt()
