"""OpenRouter's decisions response as it is on the wire, where the provider can refuse one
question and answer the others.

``schema.Answer`` has no refusal: Effect's has, but one more member of a public union breaks a
program that matches all of them, so it waits for a minor release. Until then the refusals reach
the decision model through these types, and ``Service.create_decisions`` fails on one."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, NotRequired, ReadOnly, TypedDict

from pyfect import schema as S
from pyfect._core import Effect
from pyfect.ai.ai_error import AiError
from pyfect.ai.openrouter import schema as W
from pyfect.http.response import HttpClientResponse


class Refusal(TypedDict):
    """The provider's refusal of one question, in place of its answer."""

    type: Literal["refusal"]


class Response(TypedDict):
    """``schema.DecisionsResponse`` (which is one of these) with refusals."""

    model: str
    answers: ReadOnly[Mapping[str, W.Answer | Refusal]]
    usage: W.Usage
    id: NotRequired[str]
    provider: NotRequired[str]


type Settled = Effect[tuple[Response, HttpClientResponse], AiError]

RESPONSE = S.Struct(
    Response,
    answers=S.Record(S.String, S.Union(W.ANSWER, S.Struct(Refusal))),
    usage=S.Struct(W.Usage, cost=S.Finite),
)
