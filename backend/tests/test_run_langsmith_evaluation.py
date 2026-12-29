"""Tests for how an evaluation run reports answers that have no score."""

from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

import evaluate.run_langsmith_evaluation as run

LEGAL: str = "feedback.legal correctness"
TONE: str = "feedback.appropriate tone"


def _run(rows: List[Dict[str, Any]]) -> MagicMock:
    """Run an evaluation whose results are these rows, and return the log writer."""
    table = pd.DataFrame([{"example_id": "e1", "inputs.query": "Q", **r} for r in rows])
    results = MagicMock(experiment_name="tfa-1")
    results.to_pandas.return_value = table
    with (
        patch.object(run, "Client"),
        patch.object(run.tracing.LangsmithConfig, "from_env"),
        patch.object(run, "evaluate", return_value=results),
        patch.object(run, "write_run_entry") as write,
    ):
        try:
            run.run_evaluation()
        finally:
            # The scores that exist are saved even when the run then fails.
            write.assert_called_once()
    return write


def test_run_with_every_score_succeeds_even_when_scores_are_zero() -> None:
    _run([{LEGAL: 0.0, TONE: 1.0}, {LEGAL: 0.0, TONE: 0.0}])


def test_missing_score_fails_the_run_and_names_the_judge(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(RuntimeError) as error:
        _run([{LEGAL: 1.0, TONE: 1.0}, {LEGAL: None, TONE: 1.0}])
    assert "legal correctness for 1 of 2 answers" in str(error.value)
    assert "tone" not in str(error.value)
    assert "Aggregate Summary" in capsys.readouterr().out


def test_judge_that_never_scores_fails_the_run() -> None:
    with pytest.raises(RuntimeError, match="legal correctness for 2 of 2 answers"):
        _run([{LEGAL: None, TONE: 1.0}, {LEGAL: None, TONE: 1.0}])


def test_run_without_any_feedback_fails() -> None:
    with pytest.raises(RuntimeError, match="No answer got a score"):
        _run([{}])
