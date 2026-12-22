"""One question that OpenRouter refuses leaves the others' answers standing
(Effect-TS/effect#11966, whose new ``OpenRouterDecisionModel.test.ts`` title a docstring names)."""

from __future__ import annotations

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportPrivateUsage=false
from oracle import test_ai_openrouter_decision_model as openrouter

from pyfect import testing
from pyfect.ai import ai_error as E
from pyfect.ai import decision as D
from pyfect.ai import decision_model as DM
from pyfect.ai.openrouter import client
from pyfect.result import Err, Ok

_REFUSED = openrouter.answering(openrouter._with_answers(department={"type": "refusal"}))
_TRIAGE = openrouter.TICKET_TRIAGE


@testing.effect
def test_decide_settled_keeps_the_probability_when_a_classification_is_refused():
    """OpenRouterDecisionModel / decideSettled preserves the probability when classification is refused"""  # noqa: E501
    settled = yield from openrouter.provided(
        DM.decide_settled(_TRIAGE, input=openrouter.TICKET), _REFUSED
    )
    refused = settled.outcomes[_TRIAGE.decisions["department"]]
    assert settled.outcomes[_TRIAGE.decisions["urgent"]] == Ok(D.ProbabilityAnswer(0.999))
    assert isinstance(refused, Err)
    assert refused.error.reason == "Refused"


@testing.effect
def test_decide_names_the_refused_decision():
    error = yield from openrouter._decide_error(_REFUSED)
    assert isinstance(error.reason, E.ContentPolicyError)
    assert '"department"' in error.reason.description


@testing.effect
def test_create_decisions_still_fails_on_a_refusal():
    """Its response type has no refusal, so a caller's match on the answers' types stays whole."""
    error = yield from openrouter.with_client(
        client.OpenRouterClient().flat_map(
            lambda c: c.create_decisions({"model": "m", "state": "s", "questions": {}}).flip()
        ),
        _REFUSED,
    )
    assert isinstance(error.reason, E.InvalidResponseError)
