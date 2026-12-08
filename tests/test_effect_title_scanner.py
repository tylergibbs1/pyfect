"""The title scanner reads every call shape Effect's tests register a test with.

``_effect_titles.registrations`` is what the title and body guards see of an Effect file, so a shape
it misreads hides that file's titles from both. Each test here is one shape Effect 4.2.1 uses.
"""

from __future__ import annotations

from _effect_test_calls import calls_in_source, registrations, titles_in_source, unknown_members


def _titles(source: str) -> list[str]:
    return list(titles_in_source(source))


def test_a_table_on_the_next_line_keeps_its_title() -> None:
    source = """
it.each(
  [
    ["a", 1],
    ["b", 2]
  ]
)("reads %s", (name, n) => {
  assert.strictEqual(read(name), n)
})
it.effect.each(
  [{ n: 1 }]
)("doubles $n", ({ n }) => Effect.void)
it.live.each([1, 2])("same line %s", () => Effect.void)
test.each(
  [1]
)("test.each %s", () => {})
"""
    assert _titles(source) == ["reads %s", "doubles $n", "same line %s", "test.each %s"]


def test_a_title_after_a_condition_is_read() -> None:
    source = """
it.effect.skipIf(
  process.versions.bun !== undefined
)("skipped on bun", () => Effect.void)
it.skipIf(process.platform === "win32")(
  "skipped on windows",
  () => {}
)
it.effect.runIf(isCi)("runs on ci", () => Effect.void)
"""
    assert _titles(source) == ["skipped on bun", "skipped on windows", "runs on ci"]


def test_for_prop_and_template_tables() -> None:
    source = """
it.for(
  [[1, 2]]
)("it.for %s", ([a, b]) => {})
test.for([1])("test.for %s", () => {})
it.prop("a property", { n: Schema.Number }, ({ n }) => n === n)
it.effect.prop("an effect property", [Schema.Number], ([n]) => Effect.void)
it.each`
  a    | b
  ${1} | ${2}
`("adds $a and $b", ({ a, b }) => {})
"""
    assert _titles(source) == [
        "it.for %s",
        "test.for %s",
        "a property",
        "an effect property",
        "adds $a and $b",
    ]


def test_groups_are_not_tests_but_their_tests_are() -> None:
    source = """
describe.each(
  [1, 2]
)("group %s", (n) => {
  it("inside describe.each", () => {})
})
it.layer(Layer.empty)("layer group", (it) => {
  it.effect("inside a layer", () => Effect.void)
})
it.describe.each([1])("it.describe group", () => {})
"""
    assert _titles(source) == ["inside describe.each", "inside a layer"]


def test_calls_that_are_not_tests_are_not_read() -> None:
    source = """
it.effect("real", () =>
  Effect.gen(function*() {
    const test = yield* Harness
    yield* test.send(initialized, { id: 1 })
    yield* test.initialize({ server: "features" })
    yield* sql`CREATE TABLE test (id INTEGER PRIMARY KEY)`
    const label = 'it("inside a string")' // it("inside a comment")
  }))
const withValue = it.extend("value", () => 1)
"""
    assert [(call.titles, call.text[:15]) for call in registrations(source)] == [
        (("real",), 'it.effect("real')
    ]


def test_a_title_built_at_run_time_is_reported_not_dropped() -> None:
    source = """
for (const [name, input] of cases) {
  it(name, () => check(input))
}
it.effect(Effect.provideService(Scheduler.MaxOpsBeforeYield, ops))
it("literal", () => {})
"""
    assert [(call.titles, call.expression) for call in registrations(source)] == [
        ((), "name"),
        ((), "Effect.provideService(Scheduler.MaxOpsBeforeYield, ops)"),
        (("literal",), '"literal"'),
    ]
    assert _titles(source) == ["literal"]


def test_computed_parts_of_a_title_are_placeholders() -> None:
    source = """
it.effect(
  kind + " never strands a caller",
  () => Effect.void
)
it("a " + String(n) + ` and ${m}`, () => {})
it.live(
  servername === undefined
    ? "omits the server name"
    : "sends " + servername,
  () => Effect.void
)
it(flag ? name : "half known", () => {})
"""
    assert [call.titles for call in registrations(source)] == [
        ("\0 never strands a caller",),
        ("a \0 and \0",),
        ("omits the server name", "sends \0"),
        (),
    ]


def test_a_name_bound_to_a_derived_it_registers_tests() -> None:
    source = """
const itWithHooks = it.skipIf(process.versions.bun !== undefined)
itWithHooks("runs with async hooks", async () => {})
const withValue = it.extend("value", () => 1)
withValue("runs the fixture test", ({ value }) => {})
const result = test.send(initialized)
result("not a test")
"""
    assert _titles(source) == ["runs with async hooks", "runs the fixture test"]


def test_a_curried_call_without_its_second_call_is_reported() -> None:
    (call,) = registrations("register(it.skipIf(isBun))\n")
    assert call.titles == () and call.expression == "it.skipIf(isBun)"


def test_a_call_ends_at_its_own_closing_parenthesis() -> None:
    source = """
it.each(
  [1]
)("first %s", () => {
  assert.ok(true)
})
it("second", () => {})
"""
    assert dict(calls_in_source(source)) == {
        "first %s": 'it.each(\n  [1]\n)("first %s", () => {\n  assert.ok(true)\n})',
        "second": 'it("second", () => {})',
    }


def test_an_apostrophe_in_jsx_text_does_not_swallow_the_file() -> None:
    source = """
it("renders", () => {
  render(<p>Don't panic</p>)
})
it("after", () => {})
"""
    assert _titles(source) == ["renders", "after"]


def test_a_chain_across_lines_is_one_callee() -> None:
    source = """
it
  .effect("on the next line", () => Effect.void)
it.effect
  .each([1])("each on the next line %s", () => Effect.void)
"""
    assert _titles(source) == ["on the next line", "each on the next line %s"]


def test_members_that_are_not_vitest_api_are_reported() -> None:
    source = """
const it = iterate(values)
it.next()
it.effect("a test", () => Effect.void)
it.layer(Layer.empty)((it) => {})
const withValue = it.extend("value", () => 1)
"""
    assert list(unknown_members(source)) == ["it.next"]


def test_a_regex_after_a_comment_is_a_regex() -> None:
    source = """
it("matches", () => {
  const found = lines.some((line) =>
    // a bare -f, without -l or -F
    /^complete -c x( -n '[^']*')? -f$/.test(line)
  )
  const other = lines.some((line) => /* why */ /'/.test(line))
})
it("next", () => {})
"""
    calls = dict(calls_in_source(source))
    assert set(calls) == {"matches", "next"}
    assert calls["matches"].endswith("})")
