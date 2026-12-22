"""The schemas a tool call's failures and durable record are kept with are one node per tool,
so their codecs are derived once (codecs are memoized by node), not on every call. A new node
per call made a durable agent with a tool ledger derive about 2 ms of codecs on each call: the
ledger sweep of tests/test_ai_durable.py took 3.5 s of its 5 s timeout (flake hunt run
45306276279 timed it out).
"""

from collections.abc import Callable
from typing import TypeIs

import pytest
from _ai_durable_agent import (
    Agent,
    AgentPayload,
    LookupParams,
    agent,
    agent_layer,
    memory_engine,
)

import pyfect as fx
from pyfect import schema as S
from pyfect import testing
from pyfect.ai import tool as T
from pyfect.ai import tool_ledger
from pyfect.ai import toolkit as K
from pyfect.ai._call_schemas import derived_schema
from pyfect.schema import ast
from pyfect.schema.transformation import Transformation, passthrough


def _failing_with_counted_codec() -> tuple[T.AnyTool, list[int]]:
    """A ``Lookup`` tool, and how often a codec holding its failure was derived."""
    derived = [0]

    def link(_parameters: tuple[ast.AST, ...]) -> ast.Link:
        derived[0] += 1
        same: Transformation[str, str] = passthrough()
        return ast.Link(S.String.ast, same)

    failure = S.declare(_is_text, to_codec_json=link)
    return T.make(
        "Lookup", parameters=S.Struct(LookupParams), success=S.String, failure=failure
    ), derived


def _is_text(value: object) -> TypeIs[str]:
    return isinstance(value, str)


@pytest.mark.parametrize("guarded", [False, True])
@testing.effect
def test_a_durable_agent_derives_a_tools_codecs_once_however_many_calls_it_makes(guarded: bool):
    """Every turn runs the toolkit anew. Derived per turn, the record of a call's outcome was
    over a third of the 200 turns of a ``test_ai_durable_sweep_memory`` case."""

    @fx.fn
    def derivations(turns: int):
        tool, derived = _failing_with_counted_codec()
        kit = K.make(tool)
        toolkit = tool_ledger.guard(kit, on_unknown="tell_model") if guarded else kit
        handlers = kit.to_layer(tool.handler(lambda params, _: fx.succeed(str(params["n"]))))
        layer = agent_layer(
            memory_engine(),
            run=agent(toolkit=toolkit),
            extra=handlers.pipe(fx.layer.provide_merge(tool_ledger.layer_memory)),
        )
        done = Agent.execute(AgentPayload(turns=turns, prompt="go"))
        assert (yield from done.pipe(fx.provide(layer))) == "done"
        return derived[0]

    assert (yield from derivations(6)) == (yield from derivations(2))


def test_a_derived_schema_is_made_once_per_tool_and_kind_while_its_source_is_the_same():
    tool, _ = _failing_with_counted_codec()
    other, _ = _failing_with_counted_codec()
    made: list[tuple[str, S.Top]] = []

    def make(kind: str) -> Callable[[S.Top], S.Top]:
        def run(source: S.Top) -> S.Top:
            made.append((kind, source))
            return S.Array(source)

        return run

    for _ in range(2):
        derived_schema(tool, "a", S.String, make("a"))
        derived_schema(tool, "b", S.String, make("b"))
        derived_schema(other, "a", S.String, make("other a"))
    derived_schema(tool, "a", S.Number, make("new source"))
    assert made == [
        ("a", S.String),
        ("b", S.String),
        ("other a", S.String),
        ("new source", S.Number),
    ]
