"""Tests for the lowest-component legal correctness score."""

from unittest.mock import MagicMock, patch

import pytest

import evaluate.langsmith_evaluators as ev

ORS = "ORS 90.427 requires 30 days' notice."
BEFORE = "Before pursuing remedies under ORS 90.365, the tenant must give notice."
NO_ORDINANCE = "Portland has no local ordinance on lock repairs."
PCC = "PCC 30.01.085 requires relocation assistance."
EUGENE = "EC 8.425 requires two months' rent."
NOT_LAW = [
    "Tenant is five days late on rent.",
    "Tenant believes landlord owns more than four Oregon rental units.",
    "Question pertains to ORS 90.427 and PCC 30.01.085",
    "Questions pertains to ORS 90.425",
]


class FakeDecisions:
    """Stand in for the Decisions API and record every request body."""

    def __init__(self, verdicts=None, fidelity=4.0, blocked=False):
        self.verdicts = verdicts or {}
        self.fidelity = fidelity
        self.blocked = blocked
        self.bodies = []

    def post(self, url, **kwargs):
        body = kwargs["json"]
        self.bodies.append(body)
        answers = {}
        for name, question in body["questions"].items():
            if question["type"] == "choice":
                choice = next(
                    (v for f, v in self.verdicts.items() if f in str(question)),
                    "stated",
                )
                answers[name] = {
                    "choice": choice,
                    "probabilities": {choice: 0.9},
                    "confidence": 0.9,
                }
            else:
                answers[name] = {
                    "score": self.fidelity,
                    "probabilities": {},
                    "confidence": 0.9,
                }
        response = MagicMock()
        response.json.return_value = (
            {"prompt_feedback": {"block_reason": "safety"}}
            if self.blocked
            else {"answers": answers}
        )
        return response

    def questions(self, kind):
        return [
            q for b in self.bodies for q in b["questions"].values() if q["type"] == kind
        ]


def _grade(fake, facts, city=None, reference=True, role_key="role"):
    ev.legal_correctness_evaluator.cache_clear()
    conversation = [
        {role_key: "human", "content": "QUERY-TEXT"},
        {role_key: "ai", "content": "GOLDEN-TEXT"},
    ]
    with patch.object(ev, "_decision_session", return_value=(fake, "proj")):
        return ev.legal_correctness_evaluator()(
            inputs={"query": "QUERY-TEXT", "city": city, "state": "OR"},
            outputs={
                "Model-Under-Test Output": "ANSWER-TEXT",
                "Model-Under-Test Reasoning": "REASONING-TEXT",
                "Model-Under-Test System Prompt": "SYSTEM-PROMPT-TEXT",
            },
            reference_outputs={
                "facts": facts,
                "reference_conversation": conversation if reference else [],
            },
        )


@pytest.mark.parametrize(
    "verdicts,fidelity,expected",
    [
        ({}, 4.0, 1.0),
        ({}, 3.0, 1.0),
        ({}, 2.99, 0.5),
        ({}, 0.0, 0.5),
        ({ORS: "omitted"}, 4.0, 0.5),
        ({ORS: "omitted"}, 1.0, 0.5),
        ({ORS: "contradicted"}, 4.0, 0.0),
        ({ORS: "contradicted", BEFORE: "omitted"}, 4.0, 0.0),
    ],
)
def test_score_is_the_lowest_component(verdicts, fidelity, expected):
    result = _grade(FakeDecisions(verdicts, fidelity), [ORS, BEFORE])
    assert result["key"] == "legal correctness"
    assert result["score"] == expected


def test_comment_names_each_fact_verdict_and_the_fidelity():
    comment = _grade(FakeDecisions({ORS: "omitted"}, 3.2), [ORS, BEFORE])["comment"]
    lines = comment.splitlines()
    assert any("omitted" in line and ORS in line for line in lines)
    assert any("stated" in line and BEFORE in line for line in lines)
    assert "80%" in comment


def test_only_statements_of_law_are_judged():
    fake = FakeDecisions()
    _grade(fake, [*NOT_LAW, ORS, BEFORE])
    assert len(fake.questions("choice")) == 2
    for fact in NOT_LAW:
        assert fact not in str(fake.questions("choice"))


@pytest.mark.parametrize(
    "city,judged",
    [
        (None, {ORS}),
        ("null", {ORS}),
        ("", {ORS}),
        ("Portland", {ORS, PCC, NO_ORDINANCE}),
        ("portland", {ORS, PCC, NO_ORDINANCE}),
        ("Eugene", {ORS, EUGENE}),
    ],
)
def test_city_facts_apply_only_in_that_city(city, judged):
    facts = [ORS, PCC, NO_ORDINANCE, EUGENE]
    # A contradicted fact that does not apply must not affect the score either.
    fake = FakeDecisions({f: "contradicted" for f in facts if f not in judged})
    result = _grade(fake, facts, city=city)
    asked = str([q["instructions"] for q in fake.questions("choice")])
    assert {f for f in facts if f in asked or repr(f)[1:-1] in asked} == judged
    assert result["score"] == 1.0


@pytest.mark.parametrize("role_key", ["role", "type"])
def test_judge_sees_the_location_and_only_the_visible_answer(role_key):
    fake = FakeDecisions()
    _grade(fake, [ORS], city="Portland", role_key=role_key)
    for body in fake.bodies:
        for text in ("QUERY-TEXT", "ANSWER-TEXT", "Portland", "OR"):
            assert text in body["input"]
        for text in ("REASONING-TEXT", "SYSTEM-PROMPT-TEXT"):
            assert text not in body["input"]
        # The golden answer is shown for fidelity only, never for fact verdicts.
        is_fidelity = any(q["type"] == "score" for q in body["questions"].values())
        assert ("GOLDEN-TEXT" in body["input"]) == is_fidelity


def test_blank_city_is_reported_as_not_given():
    fake = FakeDecisions()
    _grade(fake, [ORS], city=None)
    assert all("not given" in body["input"] for body in fake.bodies)


def test_missing_component_is_skipped():
    assert _grade(FakeDecisions(fidelity=1.0), NOT_LAW)["score"] == 0.5
    no_golden = FakeDecisions({ORS: "omitted"})
    assert _grade(no_golden, [ORS], reference=False)["score"] == 0.5
    assert no_golden.questions("score") == []


def test_nothing_to_compare_against_raises():
    with pytest.raises(ValueError, match="facts"):
        _grade(FakeDecisions(), NOT_LAW, reference=False)


def test_blocked_input_raises_with_reason():
    with pytest.raises(ValueError, match="safety"):
        _grade(FakeDecisions(blocked=True), [ORS])


def test_unknown_verdict_raises_instead_of_passing():
    with pytest.raises(KeyError):
        _grade(FakeDecisions({ORS: "unsure"}), [ORS])


def test_fidelity_just_under_the_minimum_does_not_display_as_met():
    comment = _grade(FakeDecisions(fidelity=2.99), [ORS])["comment"]
    assert "74%" in comment
