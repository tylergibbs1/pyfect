"""Every ported Effect title's test body is the one its port was last reviewed against (#467).

``_effect_bodies.py`` says what is recorded and how to record a review. The checkout tests skip
without the ``effect_checkout`` fixture's checkout, as ``test_effect_titles.py`` does.
"""

from __future__ import annotations

from pathlib import Path

import _effect_bodies
import pytest
from _effect_bodies import Drift, body_hash, drift, hashes_in_source, refresh
from _effect_test_calls import calls_in_source


@pytest.fixture(scope="module")
def current(effect_checkout: Path) -> dict[str, dict[str, str]]:
    return _effect_bodies.current_hashes(effect_checkout)


def test_no_ported_effect_body_changed_since_its_port_was_reviewed(
    current: dict[str, dict[str, str]], effect_checkout: Path
) -> None:
    changed = drift(_effect_bodies.load(), current).changed
    assert not changed, _effect_bodies.changed_message(changed, effect_checkout)


def test_the_record_holds_every_ported_title_and_no_other(
    current: dict[str, dict[str, str]],
) -> None:
    found = drift(_effect_bodies.load(), current)
    assert not found.unrecorded and not found.gone, _effect_bodies.unrecorded_message(found)


# --- the guard itself ----------------------------------------------------------------------

_BEFORE = """
describe("Queue", () => {
  it.effect("offers", () =>
    Effect.gen(function*() {
      const queue = yield* Queue.make<number>()
      yield* Queue.offer(queue, 1)
    }))

  it("takes", () => {
    assert.strictEqual(take(), 1)
  })
})
"""

_REFORMATTED = """
describe("Queue", () => {
  // A comment, and other line breaks, change nothing.
  it.effect("offers", () => Effect.gen(function*() {
    const queue = yield* Queue.make<number>() /* typed */
    yield* Queue.offer(queue, 1,)
  }))

  it("takes", () => { assert.strictEqual(take(), 1) })
})
"""

_CHANGED = _BEFORE.replace("Queue.offer(queue, 1)", "Queue.offerAll(queue, [1])")
_TITLES = ("offers", "takes")
_FILE = "effect/test/Queue.test.ts"


def _record(source: str) -> dict[str, dict[str, str]]:
    return {_FILE: hashes_in_source(source, _TITLES)}


def test_a_body_hash_ignores_comments_and_formatting_but_not_code() -> None:
    assert _record(_REFORMATTED) == _record(_BEFORE)
    assert _record(_CHANGED)[_FILE]["offers"] != _record(_BEFORE)[_FILE]["offers"]
    assert _record(_CHANGED)[_FILE]["takes"] == _record(_BEFORE)[_FILE]["takes"]
    # Text inside a string is code: a comment marker there is kept.
    assert body_hash('it("a", () => f("//x"))') != body_hash('it("a", () => f("//y"))')


def test_a_changed_body_is_flagged_and_an_unchanged_one_is_not() -> None:
    assert drift(_record(_BEFORE), _record(_CHANGED)) == Drift(
        changed=[(_FILE, "offers")], unrecorded=[], gone=[]
    )
    assert drift(_record(_BEFORE), _record(_REFORMATTED)) == Drift([], [], [])


def test_only_a_review_of_its_file_clears_a_changed_body() -> None:
    recorded, now = _record(_BEFORE), _record(_CHANGED)
    # Recording new ports leaves a changed body failing.
    assert drift(refresh(recorded, now), now).changed == [(_FILE, "offers")]
    assert drift(refresh(recorded, now, ["effect/test/Other.test.ts"]), now).changed
    assert drift(refresh(recorded, now, [_FILE]), now) == Drift([], [], [])
    assert drift(refresh(recorded, now, ["*"]), now) == Drift([], [], [])


def test_a_new_port_is_unrecorded_until_recorded_and_a_gone_one_is_dropped() -> None:
    recorded = {_FILE: hashes_in_source(_BEFORE, ["offers"])}
    now = {_FILE: hashes_in_source(_BEFORE, ["takes"])}
    assert drift(recorded, now) == Drift(
        changed=[], unrecorded=[(_FILE, "takes")], gone=[(_FILE, "offers")]
    )
    assert refresh(recorded, now) == now


def test_a_title_carried_by_several_calls_hashes_each_body() -> None:
    twice = _BEFORE + _BEFORE.replace('describe("Queue"', 'describe("Other"')
    changed_once = _BEFORE + _CHANGED.replace('describe("Queue"', 'describe("Other"')
    assert hashes_in_source(twice, ["offers"]) != hashes_in_source(changed_once, ["offers"])


def test_the_record_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "bodies.json"
    record = _record(_BEFORE) | {"x/test/A.test.ts": {"maps ${} to \0": "abc"}}
    _effect_bodies.dump(record, path)
    assert _effect_bodies.load(path) == record


def test_a_regex_literal_with_quotes_ends_where_its_call_does() -> None:
    # Effect's completions tests match scripts with /... '[^']*' .../: the quote in the regex
    # must not open a string that runs on into the next tests' bodies.
    source = """
describe("Fish", () => {
  it("matches", () => {
    assert.isTrue(/^complete( -n '[^']*')? -f$/.test(line))
    assert.match(script, /\\{\\s+if \\(-not "x/)
  })
  it("next", () => { f(`a`) })
})
"""
    calls = dict(calls_in_source(source))
    assert set(calls) == {"matches", "next"}
    assert calls["matches"].endswith("})") and "next" not in calls["matches"]
    later = source.replace("f(`a`)", "f(`b`)")
    assert hashes_in_source(later, ["matches"]) == hashes_in_source(source, ["matches"])
    # A string after an operator is still a string, comment markers and all.
    assert body_hash('it("u", () => f({ u: "https://a" }))') != body_hash(
        'it("u", () => f({ u: "https://b" }))'
    )
    # Division is not a regex: the quote after it still opens a string.
    assert dict(calls_in_source('it("d", () => { x = a / b; y = "/" })')) == {
        "d": 'it("d", () => { x = a / b; y = "/" })'
    }
