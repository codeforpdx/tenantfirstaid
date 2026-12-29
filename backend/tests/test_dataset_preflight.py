"""Tests for the dataset check that runs before an evaluation."""

import copy
import json
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st

from evaluate import run_langsmith_evaluation as runner
from evaluate.dataset_preflight import (
    DatasetMismatch,
    compare_examples,
    describe_mismatch,
    find_mismatch,
)
from evaluate.langsmith_dataset import (
    DEFAULT_DATASET_NAME,
    DEFAULT_JSONL,
    ScenarioId,
)


def _example(scenario_id: int | None, answer: str = "Ten days.") -> dict[str, Any]:
    metadata = {} if scenario_id is None else {"scenario_id": scenario_id}
    return {
        "metadata": metadata,
        "inputs": {"query": f"Question {scenario_id}?"},
        "outputs": {"answer": answer},
    }


def _ids(*values: int) -> tuple[ScenarioId, ...]:
    return tuple(ScenarioId(value) for value in values)


def _repo_examples() -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in DEFAULT_JSONL.read_text().splitlines()
        if line.strip() and not line.startswith("//")
    ]


def _client_with(examples: list[dict[str, Any]]) -> MagicMock:
    client = MagicMock()
    client.read_dataset.return_value = SimpleNamespace(
        id="dataset-id", example_count=len(examples), modified_at=None
    )
    client.list_examples.return_value = [SimpleNamespace(**ex) for ex in examples]
    return client


# ── compare_examples ──────────────────────────────────────────────────────────


def test_compare_ignores_the_order_of_the_examples():
    repo = [_example(1), _example(2)]
    assert compare_examples(repo=repo, langsmith=list(reversed(repo))) is None


def test_compare_sorts_each_kind_of_difference():
    mismatch = compare_examples(
        repo=[_example(9, "new"), _example(3, "new"), _example(5), _example(1)],
        langsmith=[
            _example(1),
            _example(3, "old"),
            _example(9, "old"),
            _example(12),
            _example(11),
            _example(None),
        ],
    )
    assert mismatch is not None
    assert mismatch.changed == _ids(3, 9)
    assert mismatch.only_in_repo == _ids(5)
    assert mismatch.only_in_langsmith == _ids(11, 12)
    assert len(mismatch.unlabeled) == 1
    assert "Question None?" in mismatch.unlabeled[0]


@pytest.mark.parametrize("field", ["inputs", "outputs", "metadata"])
def test_compare_notices_a_change_in_any_field(field: str):
    edited = _example(4)
    edited[field] = {**edited[field], "extra": "edited"}
    assert compare_examples(repo=[_example(4)], langsmith=[edited]) == DatasetMismatch(
        changed=_ids(4)
    )


def test_compare_notices_a_scenario_that_langsmith_has_twice():
    assert compare_examples(
        repo=[_example(4)], langsmith=[_example(4), _example(4)]
    ) == DatasetMismatch(repeated=_ids(4))


_ANSWERS = st.dictionaries(st.integers(1, 20), st.sampled_from(["a", "b"]))


@given(repo=_ANSWERS, langsmith=_ANSWERS)
def test_compare_reports_exactly_the_scenarios_that_differ(
    repo: dict[int, str], langsmith: dict[int, str]
):
    mismatch = compare_examples(
        repo=[_example(i, a) for i, a in repo.items()],
        langsmith=[_example(i, a) for i, a in langsmith.items()],
    )
    assert (mismatch is None) == (repo == langsmith)
    if mismatch is not None:
        reported = (
            *mismatch.changed,
            *mismatch.only_in_repo,
            *mismatch.only_in_langsmith,
        )
        expected = {i for i, _ in repo.items() ^ langsmith.items()}
        assert sorted(reported) == sorted(expected)


# ── find_mismatch ─────────────────────────────────────────────────────────────


def test_find_mismatch_compares_langsmith_with_the_repo_file():
    examples = _repo_examples()
    assert find_mismatch(_client_with(examples), DEFAULT_DATASET_NAME) is None

    edited = copy.deepcopy(examples)
    edited[0]["outputs"]["facts"] = ["Something else."]
    assert find_mismatch(_client_with(edited), DEFAULT_DATASET_NAME) == DatasetMismatch(
        changed=_ids(examples[0]["metadata"]["scenario_id"])
    )


# ── describe_mismatch ─────────────────────────────────────────────────────────


def test_description_gives_a_command_for_every_changed_scenario():
    text = describe_mismatch(DatasetMismatch(changed=_ids(6, 13)), "my-dataset")
    lines = [line.strip() for line in text.splitlines()]
    assert "uv run langsmith-dataset example update my-dataset 6" in lines
    assert "uv run langsmith-dataset example update my-dataset 13" in lines
    # "dataset push" skips scenarios that LangSmith already has.
    assert "dataset push" not in text
    assert "example adopt" not in text
    assert "--allow-dataset-mismatch" in text


def test_description_gives_the_push_command_for_scenarios_only_in_the_repo():
    text = describe_mismatch(DatasetMismatch(only_in_repo=_ids(22)), "my-dataset")
    lines = [line.strip() for line in text.splitlines()]
    command = f"uv run langsmith-dataset dataset push {DEFAULT_JSONL} my-dataset"
    assert command in lines
    assert "22" in text
    assert "example update" not in text


def test_description_names_scenarios_that_only_langsmith_has():
    text = describe_mismatch(
        DatasetMismatch(only_in_langsmith=_ids(31), unlabeled=("My heat is off",)),
        "my-dataset",
    )
    assert "31" in text
    assert "My heat is off" in text
    assert "uv run langsmith-dataset example adopt my-dataset" in text
    assert "uv run langsmith-dataset dataset pull my-dataset" in text
    # A forced pull would overwrite uncommitted edits to the repo file.
    assert "--force" not in text


# ── run_evaluation ────────────────────────────────────────────────────────────


@pytest.fixture
def evaluate_mock(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Replace everything in run_evaluation that would leave this machine."""
    results = MagicMock(experiment_name="tfa-test")
    results.to_pandas.return_value = pd.DataFrame()
    evaluate = MagicMock(return_value=results)
    monkeypatch.setattr(runner, "evaluate", evaluate)
    monkeypatch.setattr(runner, "legal_correctness_evaluator", MagicMock())
    monkeypatch.setattr(runner, "tone_evaluator", MagicMock())
    monkeypatch.setattr(runner, "has_uncommitted_changes", lambda: False)
    monkeypatch.setattr(runner, "check_law_index", lambda *, allow_mismatch: "yes")
    return evaluate


def _use_dataset(
    monkeypatch: pytest.MonkeyPatch, examples: list[dict[str, Any]]
) -> MagicMock:
    client = _client_with(examples)
    monkeypatch.setattr(runner, "Client", MagicMock(return_value=client))
    return client


def test_run_stops_before_generating_answers_when_the_datasets_differ(
    monkeypatch: pytest.MonkeyPatch, evaluate_mock: MagicMock
):
    client = _use_dataset(monkeypatch, _repo_examples()[1:])
    with pytest.raises(runner.DatasetMismatchError, match="dataset push"):
        runner.run_evaluation()
    evaluate_mock.assert_not_called()
    # The check only reads: the dataset is shared with the whole team.
    called = {call[0] for call in client.method_calls}
    assert called <= {"read_dataset", "list_examples"}


def test_run_records_that_the_datasets_match(
    monkeypatch: pytest.MonkeyPatch, evaluate_mock: MagicMock
):
    _use_dataset(monkeypatch, _repo_examples())
    runner.run_evaluation()
    metadata = evaluate_mock.call_args.kwargs["metadata"]
    assert metadata["Dataset matches repo"] == "yes"
    assert metadata["Law index matches repo"] == "yes"


def test_run_with_the_override_records_which_scenarios_differ(
    monkeypatch: pytest.MonkeyPatch,
    evaluate_mock: MagicMock,
    capsys: pytest.CaptureFixture[str],
):
    examples = copy.deepcopy(_repo_examples())
    examples[0]["outputs"]["facts"] = ["Something else."]
    scenario_id = examples[0]["metadata"]["scenario_id"]
    _use_dataset(monkeypatch, examples)
    runner.run_evaluation(allow_dataset_mismatch=True)
    metadata = evaluate_mock.call_args.kwargs["metadata"]
    assert metadata["Dataset matches repo"] == f"no (changed: {scenario_id})"
    assert "example update" in capsys.readouterr().err


def test_run_does_not_compare_a_dataset_that_has_no_copy_in_the_repo(
    monkeypatch: pytest.MonkeyPatch, evaluate_mock: MagicMock
):
    _use_dataset(monkeypatch, [_example(1)])
    runner.run_evaluation(dataset_name="some-other-dataset")
    metadata = evaluate_mock.call_args.kwargs["metadata"]
    assert metadata["Dataset matches repo"] == "not checked"


@pytest.mark.parametrize("uncommitted", [True, False])
def test_run_only_warns_about_uncommitted_changes(
    monkeypatch: pytest.MonkeyPatch,
    evaluate_mock: MagicMock,
    capsys: pytest.CaptureFixture[str],
    uncommitted: bool,
):
    _use_dataset(monkeypatch, _repo_examples())
    monkeypatch.setattr(runner, "has_uncommitted_changes", lambda: uncommitted)
    runner.run_evaluation()
    evaluate_mock.assert_called_once()
    err = capsys.readouterr().err
    assert ("uncommitted changes" in err) == uncommitted
    assert ("history baseline" in err) == uncommitted


@pytest.mark.parametrize(
    "flags, allowed", [([], False), (["--allow-dataset-mismatch"], True)]
)
def test_main_passes_the_override_flag(
    monkeypatch: pytest.MonkeyPatch, flags: list[str], allowed: bool
):
    run = MagicMock()
    monkeypatch.setattr(runner, "run_evaluation", run)
    monkeypatch.setattr(sys, "argv", ["run-langsmith-evaluation", *flags])
    runner.main()
    assert run.call_args.kwargs["allow_dataset_mismatch"] is allowed


def test_main_prints_a_mismatch_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    run = MagicMock(side_effect=runner.DatasetMismatchError("scenarios differ"))
    monkeypatch.setattr(runner, "run_evaluation", run)
    monkeypatch.setattr(sys, "argv", ["run-langsmith-evaluation"])
    with pytest.raises(SystemExit) as stopped:
        runner.main()
    assert stopped.value.code == 1
    assert "scenarios differ" in capsys.readouterr().err
