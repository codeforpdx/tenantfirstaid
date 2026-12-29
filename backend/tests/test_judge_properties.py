"""Property tests: rules the judge code must keep for any input, not just examples."""

import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

import evaluate.langsmith_evaluators as ev
from evaluate.result import Err, Ok, Result
from tenantfirstaid.location import OregonCity

QUESTIONS: List[ev.DecisionQuestion] = [
    {
        "type": "score",
        "instructions": "How good?",
        "criteria": ["Bad.", "OK.", "Good."],
    },
    {"type": "choice", "instructions": "Which?", "criteria": {"a": "A.", "b": "B."}},
    {"type": "noul", "instructions": "Is it?"},
]

# Any JSON value, using the field names of a real reply often enough to matter.
FIELDS = ["q", "answers", "choice", "score", "noul", "prompt_feedback", "block_reason"]
ANY_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.sampled_from("abc"),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(st.sampled_from(FIELDS), inner, max_size=4)
    ),
    max_leaves=12,
)
# A reply of the right shape whose answer may hold a wrong value.
NEAR_REPLY = st.builds(
    lambda answer: {"answers": {"q": answer}},
    st.dictionaries(st.sampled_from(["choice", "score", "noul"]), ANY_JSON)
    | st.fixed_dictionaries(
        {
            "choice": st.sampled_from("abc"),
            "probabilities": ANY_JSON
            | st.dictionaries(st.sampled_from("abc"), ANY_JSON | st.floats(0, 1)),
        }
    ),
)


def _ask(
    reply: Any, question: ev.DecisionQuestion
) -> Result[Dict[str, ev.DecisionAnswer]]:
    session = MagicMock()
    session.post.return_value.json.return_value = reply
    with patch.object(ev, "_decision_session", return_value=(session, "proj")):
        return ev._ask("INPUT", {"q": question})


@given(ANY_JSON | NEAR_REPLY, st.sampled_from(QUESTIONS))
def test_any_reply_gives_a_usable_answer_or_an_error(
    reply: Any, question: ev.DecisionQuestion
) -> None:
    result = _ask(reply, question)
    if isinstance(result, Err):
        return
    value: Any = dict(result.value["q"])[question["type"]]
    if question["type"] == "choice":
        assert value in ("a", "b")
        assert 0 <= result.value["q"]["probabilities"][value] <= 1 + 1e-5
    else:
        assert not isinstance(value, bool) and math.isfinite(value)
        highest = 2 if question["type"] == "score" else 1
        assert value == pytest.approx(min(max(value, 0), highest), abs=1e-5)


FACT_TEXT = st.text(max_size=20) | st.builds(
    "{} {}{}".format,
    st.sampled_from(["ORS", "PCC", "EC", "OAR", "Portland", "Eugene", "Oregon"]),
    st.integers(0, 99),
    st.text(max_size=10),
)


@given(
    listed=st.lists(st.tuples(FACT_TEXT, st.sampled_from(ev.FactVerdict)), max_size=5),
    fidelity=st.floats(0, 4),
    nonsense=st.floats(0, 1),
    conflict=st.floats(0, 1),
    city=st.sampled_from([None, "", "null", "Portland", "eugene", "Salem"]),
    reply=st.sampled_from(["", " \n", "An answer."]),
    has_golden=st.booleans(),
)
def test_legal_score_is_zero_for_no_answer_and_else_the_lowest_component(
    listed: List[Tuple[str, ev.FactVerdict]],
    fidelity: float,
    nonsense: float,
    conflict: float,
    city: Optional[str],
    reply: str,
    has_golden: bool,
) -> None:
    local = OregonCity.from_maybe_str(city if city not in ("", "null") else None)
    verdicts = [
        verdict
        for text, verdict in listed
        if isinstance(ev._classify_fact(text.strip(), local), ev.LegalFact)
    ]
    assume(verdicts or has_golden)

    def post(url: str, **kwargs: Any) -> MagicMock:
        answers: Dict[str, Dict[str, Any]] = {
            "nonsense": {"noul": nonsense},
            "fidelity": {"score": fidelity},
            "conflict": {"noul": conflict},
        }
        for number, verdict in enumerate(verdicts, 1):
            answers[f"fact{number}"] = {
                "choice": verdict.value,
                "probabilities": {verdict.value: 0.9},
            }
        response = MagicMock()
        response.json.return_value = {"answers": answers}
        return response

    golden = [{"role": "ai", "content": "GOLDEN"}] if has_golden else []
    session = MagicMock(post=post)
    with patch.object(ev, "_decision_session", return_value=(session, "proj")):
        score = ev.legal_correctness_evaluator()(
            inputs={"query": "Q", "city": city, "state": "OR"},
            outputs={"Model-Under-Test Output": reply},
            reference_outputs={
                "facts": [text for text, _ in listed],
                "reference_conversation": golden,
            },
        )["score"]

    grades = {"stated": 1.0, "omitted": 0.5, "contradicted": 0.0}
    components = [grades[verdict.value] for verdict in verdicts]
    if has_golden:
        components.append(1.0 if fidelity >= 3 else 0.5)
        components.append(0.0 if conflict >= 0.5 else 1.0)
    is_answer = bool(reply.strip()) and nonsense < 0.5
    assert score == (min(components) if is_answer else 0.0)


GOOD_SECTION = (
    "## {}\n\nDoes it hedge?\n\n- None (1.0): Fine.\n- Some (0.5): Not fine.\n"
)
SLIPS = [
    " - Pervasive (0.0): Indented.\n",
    "* Pervasive (0.0): Wrong bullet.\n",
    "* Pervasive (0): Wrong bullet and no decimal.\n",
    "-Pervasive (0.0): No space.\n",
    "- Pervasive (0): No decimal.\n",
    "- Pervasive (0.0) No colon.\n",
    "Pervasive (0.0): No bullet.\n",
    "##Casual\n",
    "### Casual\n",
    "- Some (0.0): Twice.\n",
]


@given(st.sampled_from(SLIPS), st.integers(0, 14))
def test_a_slip_on_any_line_of_a_rubric_is_an_error(slip: str, line: int) -> None:
    lines = (GOOD_SECTION.format("A") + GOOD_SECTION.format("B")).splitlines(True)
    text = "".join([*lines[:line], slip, *lines[line:]])
    assert isinstance(_parse(text), Err), text


@pytest.mark.parametrize("subsection", ["(0)", "(1)", "(3)", "(1)(b)"])
def test_a_question_may_cite_any_subsection(subsection: str) -> None:
    question = f"Does it hedge on ORS 90.427{subsection}?"
    result = _parse(GOOD_SECTION.format("A").replace("Does it hedge?", question))
    assert isinstance(result, Ok)
    assert [rubric.text for rubric in result.value] == [question]


@given(st.text(alphabet="#- ()10.5:AB\n", max_size=60))
def test_any_text_is_parsed_or_refused_without_a_crash(text: str) -> None:
    result = _parse(text)
    if isinstance(result, Ok):
        assert all(question.title and question.text for question in result.value)


def _parse(text: str) -> Result[List[ev.RubricQuestion]]:
    path = MagicMock(spec=Path)
    path.name = "tone.md"
    path.read_text.return_value = text
    return ev._parse_rubric(path)
