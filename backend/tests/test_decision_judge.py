"""Tests for the decision-model judge in evaluate/langsmith_evaluators.py."""

from typing import Any, Callable, Dict, Iterator
from unittest.mock import MagicMock, patch

import pytest
import requests
from langsmith.evaluation import run_evaluator

import evaluate.langsmith_evaluators as ev
from evaluate.result import Err, unwrap

URL: str = (
    "https://aiplatform.googleapis.com/v1beta1/projects/proj/locations/global/decisions"
)


def _response(payload: Dict[str, Any]) -> MagicMock:
    response = MagicMock()
    response.json.return_value = payload
    return response


def _answer(score: float) -> Dict[str, Any]:
    return {
        "answers": {
            "rubric": {
                "type": "score",
                "score": score,
                "confidence": 0.7,
                "probabilities": {"0": 0.1, "1": 0.2, "2": 0.7},
            }
        }
    }


@pytest.fixture(autouse=True)
def _clear_caches() -> Iterator[None]:
    cached = (
        ev.legal_correctness_evaluator,
        ev.tone_evaluator,
        ev.citation_accuracy_evaluator,
    )
    for factory in cached:
        factory.cache_clear()
    yield
    for factory in cached:
        factory.cache_clear()


def _call(evaluator: Callable[..., ev.Feedback]) -> ev.Feedback:
    return evaluator(
        inputs={"query": "QUERY-TEXT"},
        outputs={
            "Model-Under-Test Output": "OUTPUT-TEXT",
            "Model-Under-Test System Prompt": "SYSTEM-PROMPT-TEXT",
        },
        reference_outputs={"facts": "REFERENCE-TEXT"},
    )


@pytest.mark.parametrize(
    "factory,key",
    [
        (ev.legal_correctness_evaluator, "legal correctness"),
        (ev.tone_evaluator, "appropriate tone"),
        (ev.citation_accuracy_evaluator, "citation accuracy"),
    ],
)
def test_langsmith_files_a_failed_judge_under_its_own_name(
    factory: Callable[[], Callable[..., ev.Feedback]], key: str
) -> None:
    # LangSmith reads the name from the source, so only a literal one works.
    evaluator: Any = factory()
    assert getattr(run_evaluator(evaluator), "feedback_keys") == [key]


def test_request_and_normalized_score() -> None:
    session = MagicMock()
    session.post.return_value = _response(_answer(1.5))

    with patch.object(ev, "_decision_session", return_value=(session, "proj")):
        result = _call(ev.citation_accuracy_evaluator())

    assert result["key"] == "citation accuracy"
    assert result["score"] == pytest.approx(0.75)
    assert "0.7" in result["comment"]

    (url,), kwargs = session.post.call_args
    assert url == URL
    assert kwargs["headers"] == {"X-Goog-User-Project": "proj"}
    assert kwargs["timeout"] > 0

    body = kwargs["json"]
    assert body["model"] == "gemini-decision-2"
    for text in ("QUERY-TEXT", "OUTPUT-TEXT", "REFERENCE-TEXT"):
        assert text in body["input"]
    # The judge ignores instructions in the input, so the input holds only data.
    for text in ("SYSTEM-PROMPT-TEXT", "Disregard", "to help you evaluate"):
        assert text not in body["input"]

    question = body["questions"]["rubric"]
    assert question["type"] == "score"
    levels = [level.split(". ")[0] for level in question["criteria"]]
    assert levels == ["Score 0.0", "Score 0.5", "Score 1.0"]
    rubric_text = (ev.EVALUATORS_DIR / "citation_accuracy.md").read_text().strip()
    assert rubric_text in question["instructions"]


def test_http_error_propagates() -> None:
    session = MagicMock()
    session.post.return_value.raise_for_status.side_effect = requests.HTTPError("429")

    with patch.object(ev, "_decision_session", return_value=(session, "proj")):
        with pytest.raises(requests.HTTPError):
            _call(ev.tone_evaluator())


def test_blocked_input_raises_with_reason() -> None:
    session = MagicMock()
    session.post.return_value = _response(
        {"prompt_feedback": {"block_reason": "safety"}}
    )

    with patch.object(ev, "_decision_session", return_value=(session, "proj")):
        with pytest.raises(ValueError, match="safety"):
            _call(ev.tone_evaluator())


SCORE_QUESTION: ev.ScoreQuestion = {
    "type": "score",
    "instructions": "How good?",
    "criteria": ["Bad.", "Good."],
}
CHOICE_QUESTION: ev.ChoiceQuestion = {
    "type": "choice",
    "instructions": "Which?",
    "criteria": {"a": "A.", "b": "B."},
}
NOUL_QUESTION: ev.NoulQuestion = {"type": "noul", "instructions": "Is it?"}


@pytest.mark.parametrize("question", [SCORE_QUESTION, CHOICE_QUESTION, NOUL_QUESTION])
@pytest.mark.parametrize("value", [{}, {"confidence": 0.9}, None, "null"])
def test_a_question_without_a_value_is_an_error_that_names_it(
    question: ev.DecisionQuestion, value: Any
) -> None:
    kind = question["type"]
    answer = {kind: None} if value == "null" else value
    session = MagicMock()
    session.post.return_value = _response(
        {"answers": {"good": {"noul": 0.0}, "bad": answer}}
    )
    with patch.object(ev, "_decision_session", return_value=(session, "proj")):
        result = ev._ask("INPUT", {"good": NOUL_QUESTION, "bad": question})
    assert isinstance(result, Err)
    assert f"did not answer bad (expected a {kind}" in str(result.error)


def test_a_value_of_zero_is_an_answer() -> None:
    session = MagicMock()
    session.post.return_value = _response(
        {"answers": {"a": {"noul": 0.0}, "b": {"score": 0}}}
    )
    with patch.object(ev, "_decision_session", return_value=(session, "proj")):
        answers = unwrap(ev._ask("INPUT", {"a": NOUL_QUESTION, "b": SCORE_QUESTION}))
    assert answers["a"]["noul"] == 0.0


def test_session_uses_project_credentials_and_retries_posts() -> None:
    gcp = MagicMock()
    gcp.project = "proj"
    ev._decision_session.cache_clear()
    try:
        with (
            patch.object(ev.GcpEnvironment, "from_env", return_value=gcp),
            patch.object(ev, "AuthorizedSession") as session_class,
        ):
            session, project = ev._decision_session()
    finally:
        ev._decision_session.cache_clear()

    assert project == "proj"
    session_class.assert_called_once_with(gcp.load_credentials.return_value)
    assert session is session_class.return_value

    prefix, adapter = session.mount.call_args.args
    assert prefix == "https://"
    retry = adapter.max_retries
    assert retry.total >= 3
    assert 429 in retry.status_forcelist
    assert "POST" in retry.allowed_methods
    assert retry.backoff_factor > 0
