"""Tests for evaluate/langsmith_dataset.py."""

import enum
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import httpx2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from langsmith import Client
from langsmith.schemas import TracerSessionResult
from langsmith.types import Run

from evaluate.langsmith_dataset import (
    RETENTION_DAYS,
    ScenarioId,
    _adopt_metadata,
    _adopt_warnings,
    _apply_dataset_schemas,
    _as_utc,
    _check_retrieval_from_traces,
    _collect_experiment_traces,
    _datastore_unchanged_since_experiment,
    _example_content_diff,
    _experiment_scores,
    _extract_rubric,
    _git_is_clean,
    _load_dataset_schemas,
    _load_examples,
    _load_metadata_schema,
    _message_text,
    _query_preview,
    _query_text,
    _read_jsonl,
    _render_transcript,
    _scan_pii,
    _tabulate,
    _unlabeled_label,
    _Validate,
    _warn_pii,
    build_parser,
    cmd_dataset_create,
    cmd_dataset_delete,
    cmd_dataset_diff,
    cmd_dataset_list,
    cmd_dataset_merge,
    cmd_dataset_pull,
    cmd_dataset_push,
    cmd_dataset_validate,
    cmd_example_adopt,
    cmd_example_append,
    cmd_example_list,
    cmd_example_remove,
    cmd_example_show,
    cmd_example_update,
    cmd_experiment_compare,
    cmd_experiment_markdown,
    cmd_experiment_results,
    cmd_experiment_show,
    cmd_experiment_stats,
    cmd_run_exemplars,
    cmd_run_show,
    cmd_run_trace,
    local_or_remote,
    make_client,
)
from evaluate.tracing import LangsmithConfig

# ── helpers ────────────────────────────────────────────────────────────────────


def _make_valid_record(scenario_id: int = 1) -> dict:
    return {
        "metadata": {
            "scenario_id": scenario_id,
            "city": "Portland",
            "state": "OR",
            "tags": ["city-Portland", "state-OR"],
            "dataset_split": ["train"],
        },
        "inputs": {
            "city": "Portland",
            "state": "OR",
            "query": "Can my landlord evict me?",
        },
        "outputs": {
            "facts": ["ORS 90.394 requires written notice."],
            "reference_conversation": [
                {
                    "type": "human",
                    "content": "Can my landlord evict me?",
                    "additional_kwargs": {},
                    "response_metadata": {},
                }
            ],
        },
    }


def _make_scenario(scenario_id: int = 1, query: str = "test query") -> dict:
    return {
        "metadata": {"scenario_id": scenario_id, "city": "Portland", "state": "OR"},
        "inputs": {"query": query, "city": "Portland", "state": "OR"},
        "outputs": {"facts": ["fact 1"], "reference_conversation": []},
    }


def _make_remote_example(scenario_id: int):
    ex = MagicMock()
    ex.id = uuid4()
    ex.metadata = {"scenario_id": scenario_id}
    return ex


def _make_unlabeled_remote_example(
    query: str = "unlabeled question", created_at=None, city="Portland"
):
    """A remote example authored by hand in the LangSmith UI: no scenario_id."""
    ex = MagicMock()
    ex.id = uuid4()
    ex.metadata = {"dataset_split": ["base"]}
    ex.inputs = {"query": query, "city": city, "state": "OR"}
    ex.outputs = {"facts": [], "reference_conversation": []}
    ex.created_at = created_at or datetime(2026, 1, 1, tzinfo=timezone.utc)
    return ex


# ── _read_jsonl ────────────────────────────────────────────────────────────────


def test_read_jsonl_parses_records(tmp_path):
    f = tmp_path / "data.jsonl"
    f.write_text('{"a": 1}\n{"a": 2}\n')
    assert _read_jsonl(f) == [{"a": 1}, {"a": 2}]


def test_read_jsonl_skips_blank_lines(tmp_path):
    f = tmp_path / "data.jsonl"
    f.write_text('{"a": 1}\n\n{"a": 2}\n')
    assert _read_jsonl(f) == [{"a": 1}, {"a": 2}]


def test_read_jsonl_skips_comment_lines(tmp_path):
    f = tmp_path / "data.jsonl"
    f.write_text('// this is a comment\n{"a": 1}\n')
    assert _read_jsonl(f) == [{"a": 1}]


def test_read_jsonl_with_line_numbers(tmp_path):
    f = tmp_path / "data.jsonl"
    f.write_text('// comment\n\n{"a": 1}\n{"a": 2}\n')
    result = _read_jsonl(f, with_line_numbers=True)
    assert result == [(3, {"a": 1}), (4, {"a": 2})]


def test_read_jsonl_empty_file(tmp_path):
    f = tmp_path / "data.jsonl"
    f.write_text("")
    assert _read_jsonl(f) == []


def test_read_jsonl_validate_valid(tmp_path):
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record()) + "\n")
    _read_jsonl(f, validate=_Validate("error", schema=DEFAULT_SCHEMA))


def test_read_jsonl_validate_error_raises(tmp_path):
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps({"metadata": {"scenario_id": 1}, "outputs": {}}) + "\n")
    with pytest.raises(ValueError, match="Line 1"):
        _read_jsonl(f, validate=_Validate("error", schema=DEFAULT_SCHEMA))


def test_read_jsonl_validate_reports_all_errors(tmp_path):
    """All invalid records are reported, not just the first."""
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    bad = {"metadata": {"scenario_id": 1}, "outputs": {}}
    f.write_text(
        json.dumps(bad)
        + "\n"
        + json.dumps({**bad, "metadata": {"scenario_id": 2}})
        + "\n"
    )
    with pytest.raises(ValueError) as exc:
        _read_jsonl(f, validate=_Validate("error", schema=DEFAULT_SCHEMA))
    msg = str(exc.value)
    assert "Line 1" in msg
    assert "Line 2" in msg


def test_read_jsonl_validate_warn_continues(tmp_path, capsys):
    """validate='warn' prints to stderr but still returns all records."""
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    bad = {"metadata": {"scenario_id": 1}, "outputs": {}}
    f.write_text(json.dumps(bad) + "\n")
    result = _read_jsonl(f, validate=_Validate("warn", schema=DEFAULT_SCHEMA))
    err = capsys.readouterr().err
    assert result == [bad]
    assert "warning" in err
    assert "Line 1" in err


# ── ScenarioId ─────────────────────────────────────────────────────────────────


def test_scenario_id_parse_accepts_int():
    sid = ScenarioId.parse(7)
    assert sid == 7
    assert isinstance(sid, ScenarioId)


def test_scenario_id_parse_rejects_bool():
    """True/False are ints in Python but must never be mistaken for a real id."""
    assert ScenarioId.parse(True) is None
    assert ScenarioId.parse(False) is None


def test_scenario_id_parse_rejects_non_int():
    assert ScenarioId.parse("7") is None
    assert ScenarioId.parse(None) is None


def test_scenario_id_parse_accepts_whole_number_float():
    """The metadata schema's "integer" type accepts a fractionless JSON number
    (e.g. 5.0), so parse must too or a schema-valid scenario_id would be
    silently treated as unlabeled."""
    sid = ScenarioId.parse(7.0)
    assert sid == 7
    assert isinstance(sid, ScenarioId)
    assert ScenarioId.parse(7.5) is None


def test_scenario_id_parse_is_idempotent():
    """parse(already-a-ScenarioId) must return it unchanged, not raise — ScenarioId's
    own __new__ rejects non-plain-int construction, which would otherwise make
    parse(parse(x)) crash."""
    sid = ScenarioId(7)
    assert ScenarioId.parse(sid) is sid


def test_scenario_id_from_metadata_reads_metadata_dict():
    assert ScenarioId.from_metadata({"scenario_id": 3}) == 3
    assert ScenarioId.from_metadata({"scenario_id": "3"}) is None
    assert ScenarioId.from_metadata({}) is None
    assert ScenarioId.from_metadata(None) is None


def test_scenario_id_is_usable_as_dict_key_and_sortable():
    """ScenarioId must behave like a plain int for the places that key or sort on it."""
    assert {ScenarioId(3): "x"} == {3: "x"}
    assert sorted([ScenarioId(3), ScenarioId(1), ScenarioId(2)]) == [1, 2, 3]


# ── ScenarioId.from_example ───────────────────────────────────────────────────


def test_scenario_id_from_example_returns_id():
    assert ScenarioId.from_example({"metadata": {"scenario_id": 42}}) == 42


def test_scenario_id_from_example_raises_on_missing():
    with pytest.raises(ValueError, match="missing scenario_id"):
        ScenarioId.from_example({"metadata": {}})


def test_scenario_id_from_example_raises_on_missing_metadata():
    with pytest.raises(ValueError, match="missing scenario_id"):
        ScenarioId.from_example({})


def test_scenario_id_from_example_missing_error_has_no_full_record():
    """The exception message must not dump the whole example dict (which may contain
    a tenant's verbatim question in inputs.query) — only a short preview."""
    example = {
        "metadata": {},
        "inputs": {"query": "my landlord is trying to evict me because I am sick"},
        "outputs": {},
    }
    with pytest.raises(ValueError) as exc_info:
        ScenarioId.from_example(example)
    assert "outputs" not in str(exc_info.value)


def test_scenario_id_from_example_or_returns_default_when_missing():
    assert ScenarioId.from_example_or({"metadata": {}}, None) is None
    assert ScenarioId.from_example_or({}, -1) == -1


def test_scenario_id_from_example_or_default_ignored_when_present():
    assert ScenarioId.from_example_or({"metadata": {"scenario_id": 7}}, None) == 7


def test_scenario_id_from_example_or_falsy_default_is_returned():
    """A default of 0 or None must not be mistaken for "no default given"."""
    assert ScenarioId.from_example_or({"metadata": {}}, 0) == 0


def test_scenario_id_rejects_string_construction():
    """ScenarioId("7") must not silently bypass parse()'s validation."""
    with pytest.raises(TypeError, match="plain int"):
        ScenarioId("7")  # ty: ignore[invalid-argument-type]


# ── ScenarioId.partition ──────────────────────────────────────────────────────


def test_scenario_id_partition_splits_labeled_and_unlabeled():
    labeled = _make_scenario(1)
    unlabeled = {"metadata": {"dataset_split": ["base"]}, "inputs": {}, "outputs": {}}
    by_id, leftovers = ScenarioId.partition([labeled, unlabeled])

    assert by_id == {1: labeled}
    assert leftovers == [unlabeled]


def test_scenario_id_partition_all_labeled():
    by_id, leftovers = ScenarioId.partition([_make_scenario(1), _make_scenario(2)])
    assert sorted(by_id) == [1, 2]
    assert leftovers == []


def test_scenario_id_partition_missing_metadata_key():
    """An example with no metadata at all is unlabeled, not an error."""
    by_id, leftovers = ScenarioId.partition([{"inputs": {}, "outputs": {}}])
    assert by_id == {}
    assert len(leftovers) == 1


# ── ScenarioId.existing_ids ───────────────────────────────────────────────────


def test_scenario_id_existing_ids_returns_labeled_ids_only():
    examples = [
        _make_remote_example(1),
        _make_remote_example(2),
        _make_unlabeled_remote_example(),
    ]
    assert ScenarioId.existing_ids(examples) == {1, 2}


def test_scenario_id_existing_ids_deduplicates():
    examples = [_make_remote_example(1), _make_remote_example(1)]
    assert ScenarioId.existing_ids(examples) == {1}


def test_scenario_id_existing_ids_empty_when_none_labeled():
    examples = [_make_unlabeled_remote_example(), _make_unlabeled_remote_example()]
    assert ScenarioId.existing_ids(examples) == set()


# ── ScenarioId.sort_key ───────────────────────────────────────────────────────


def test_scenario_id_sort_key_orders_labeled_before_unlabeled():
    labeled = _make_remote_example(5)
    unlabeled = _make_unlabeled_remote_example()
    assert sorted([labeled, unlabeled], key=ScenarioId.sort_key) == [
        labeled,
        unlabeled,
    ]


def test_scenario_id_sort_key_labeled_sorts_by_scenario_id():
    ex1 = _make_remote_example(1)
    ex2 = _make_remote_example(2)
    assert sorted([ex2, ex1], key=ScenarioId.sort_key) == [ex1, ex2]


def test_scenario_id_sort_key_unlabeled_sorts_by_example_id():
    ex_a = _make_unlabeled_remote_example()
    ex_a.id = "aaa"
    ex_b = _make_unlabeled_remote_example()
    ex_b.id = "bbb"
    assert ScenarioId.sort_key(ex_a) == (1, "aaa")
    assert sorted([ex_b, ex_a], key=ScenarioId.sort_key) == [ex_a, ex_b]


# ── _unlabeled_label ──────────────────────────────────────────────────────────


def test_unlabeled_label_includes_query_preview():
    label = _unlabeled_label({"inputs": {"query": "Can my landlord evict me?"}})
    assert "no scenario_id" in label
    assert "Can my landlord evict me?" in label


def test_unlabeled_label_truncates_long_query():
    label = _unlabeled_label({"inputs": {"query": "x" * 200}})
    assert label.endswith("...")
    assert len(label) < 100


def test_unlabeled_label_handles_empty_query():
    assert "<empty query>" in _unlabeled_label({"inputs": {"query": "   "}})
    assert "<empty query>" in _unlabeled_label({})


# ── _tabulate ──────────────────────────────────────────────────────────────────


def test_tabulate_prints_rows(capsys):
    _tabulate([("a", "bb"), ("ccc", "d")])
    out = capsys.readouterr().out
    assert "a" in out
    assert "ccc" in out


def test_tabulate_prints_headers(capsys):
    _tabulate([("val1", "val2")], headers=("COL1", "COL2"))
    out = capsys.readouterr().out
    assert "COL1" in out
    assert "COL2" in out
    assert "---" in out


def test_tabulate_empty_rows_no_output(capsys):
    _tabulate([])
    assert capsys.readouterr().out == ""


# ── _extract_rubric ────────────────────────────────────────────────────────────


def test_extract_rubric_returns_content():
    text = "Some preamble\n<Rubric>\nScore 1-5 based on accuracy.\n</Rubric>\nSome postamble"
    assert _extract_rubric(text) == "Score 1-5 based on accuracy.\n"


def test_extract_rubric_raises_when_missing():
    with pytest.raises(ValueError, match="Could not find"):
        _extract_rubric("No rubric tags here.")


def test_extract_rubric_strips_surrounding_whitespace():
    text = "<Rubric>\n\n  Be accurate.  \n\n</Rubric>"
    assert _extract_rubric(text) == "Be accurate.\n"


# ── local_or_remote ────────────────────────────────────────────────────────────


def test_local_or_remote_jsonl_returns_path():
    result = local_or_remote("my-dataset.jsonl")
    assert isinstance(result, Path)
    assert result == Path("my-dataset.jsonl")


def test_local_or_remote_name_returns_str():
    result = local_or_remote("my-remote-dataset")
    assert isinstance(result, str)
    assert result == "my-remote-dataset"


# ── _git_is_clean ──────────────────────────────────────────────────────────────


def test_git_is_clean_returns_true_when_no_output(tmp_path):
    f = tmp_path / "clean.jsonl"
    f.touch()
    mock_result = MagicMock(returncode=0, stdout="")
    with patch("subprocess.run", return_value=mock_result):
        assert _git_is_clean(f) is True


def test_git_is_clean_returns_false_when_dirty(tmp_path):
    f = tmp_path / "dirty.jsonl"
    f.touch()
    mock_result = MagicMock(returncode=0, stdout=" M dirty.jsonl\n")
    with patch("subprocess.run", return_value=mock_result):
        assert _git_is_clean(f) is False


def test_git_is_clean_returns_false_on_nonzero_exit(tmp_path):
    f = tmp_path / "file.jsonl"
    f.touch()
    mock_result = MagicMock(returncode=1, stdout="")
    with patch("subprocess.run", return_value=mock_result):
        assert _git_is_clean(f) is False


# ── _load_dataset_schemas ──────────────────────────────────────────────────────


def test_load_dataset_schemas_returns_dicts():
    inputs_schema, outputs_schema = _load_dataset_schemas()
    assert isinstance(inputs_schema, dict)
    assert isinstance(outputs_schema, dict)


def test_load_dataset_schemas_inputs_has_query():
    inputs_schema, _ = _load_dataset_schemas()
    assert "query" in inputs_schema.get("properties", {})


def test_load_metadata_schema_returns_metadata_properties():
    schema = _load_metadata_schema()
    assert "scenario_id" in schema.get("properties", {})


# ── _apply_dataset_schemas ─────────────────────────────────────────────────────


def test_apply_dataset_schemas_sends_patch():
    from langsmith import utils as langsmith_utils

    mock_client = MagicMock()
    mock_client._headers = {"Authorization": "Bearer test"}
    mock_client.request_with_retries.return_value = MagicMock()

    with patch.object(langsmith_utils, "raise_for_status_with_text"):
        _apply_dataset_schemas(mock_client, "abc-123")

    call_args = mock_client.request_with_retries.call_args
    assert call_args[0][0] == "PATCH"
    assert "/datasets/abc-123" in call_args[0][1]
    payload = json.loads(call_args[1]["data"])
    assert "inputs_schema_definition" in payload
    assert "outputs_schema_definition" in payload


# ── make_client ────────────────────────────────────────────────────────────────


def test_make_client_raises_without_api_key():
    with patch(
        "evaluate.tracing.LangsmithConfig.from_env",
        return_value=LangsmithConfig(api_key=None),
    ):
        with pytest.raises(RuntimeError, match="LANGSMITH_API_KEY"):
            make_client()


# ── _load_examples ─────────────────────────────────────────────────────────────


def test_load_examples_from_path(tmp_path):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record()) + "\n")
    mock_client = MagicMock()
    result = _load_examples(f, mock_client)
    assert result == [_make_valid_record()]
    mock_client.read_dataset.assert_not_called()


def test_load_examples_from_remote():
    remote_ex = _make_remote_example(1)
    remote_ex.inputs = {"query": "test"}
    remote_ex.outputs = {"facts": []}
    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [remote_ex]
    result = _load_examples("my-dataset", mock_client)
    assert len(result) == 1
    assert result[0]["metadata"] == remote_ex.metadata


# ── build_parser ───────────────────────────────────────────────────────────────


def test_parser_dataset_validate_defaults():
    from evaluate.langsmith_dataset import DEFAULT_JSONL, DEFAULT_SCHEMA

    parser = build_parser()
    args = parser.parse_args(["dataset", "validate"])
    assert args.file == DEFAULT_JSONL
    assert args.schema == DEFAULT_SCHEMA


def test_parser_example_update_routes_correctly():
    parser = build_parser()
    args = parser.parse_args(["example", "update", "42"])
    assert args.scenario_id == 42
    assert args.func.__name__ == "cmd_example_update"


def test_parser_example_update_accepts_custom_file(tmp_path):
    from evaluate.langsmith_dataset import DEFAULT_DATASET_NAME

    f = tmp_path / "custom.jsonl"
    f.write_text("")
    parser = build_parser()
    args = parser.parse_args(["example", "update", DEFAULT_DATASET_NAME, "1", str(f)])
    assert args.scenario_id == 1
    assert args.file == f


def test_parser_dataset_push_defaults():
    from evaluate.langsmith_dataset import DEFAULT_DATASET_NAME, DEFAULT_JSONL

    parser = build_parser()
    args = parser.parse_args(["dataset", "push"])
    assert args.file == DEFAULT_JSONL
    assert args.remote == DEFAULT_DATASET_NAME


# ── cmd_dataset_list ───────────────────────────────────────────────────────────


def test_cmd_dataset_list_no_datasets(capsys):
    mock_client = MagicMock()
    mock_client.list_datasets.return_value = []
    args = MagicMock()
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_list(args)
    assert "No datasets" in capsys.readouterr().out


def test_cmd_dataset_list_shows_names(capsys):
    mock_ds = MagicMock()
    mock_ds.name = "my-dataset"
    mock_ds.id = uuid4()
    mock_client = MagicMock()
    mock_client.list_datasets.return_value = [mock_ds]
    args = MagicMock()
    args.no_header = True
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_list(args)
    assert "my-dataset" in capsys.readouterr().out


# ── cmd_dataset_create ─────────────────────────────────────────────────────────


def test_cmd_dataset_create_new(capsys):
    mock_client = MagicMock()
    mock_client.has_dataset.return_value = False
    mock_ds = MagicMock(id=uuid4())
    mock_client.create_dataset.return_value = mock_ds
    args = MagicMock()
    args.name = "new-dataset"
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_create(args)
    mock_client.create_dataset.assert_called_once()
    assert "Created" in capsys.readouterr().out


def test_cmd_dataset_create_already_exists_exits(capsys):
    mock_client = MagicMock()
    mock_client.has_dataset.return_value = True
    args = MagicMock()
    args.name = "existing-dataset"
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit) as exc:
            cmd_dataset_create(args)
    assert exc.value.code == 1
    assert "already exists" in capsys.readouterr().out


# ── cmd_dataset_delete ─────────────────────────────────────────────────────────


def test_cmd_dataset_delete_found(capsys):
    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    args = MagicMock()
    args.name = "my-dataset"
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_delete(args)
    mock_client.delete_dataset.assert_called_once_with(dataset_id=mock_ds.id)
    assert "Deleted" in capsys.readouterr().out


def test_cmd_dataset_delete_not_found_exits(capsys):
    from langsmith import utils as langsmith_utils

    mock_client = MagicMock()
    mock_client.read_dataset.side_effect = langsmith_utils.LangSmithNotFoundError(
        "not found"
    )
    args = MagicMock()
    args.name = "missing"
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit) as exc:
            cmd_dataset_delete(args)
    assert exc.value.code == 1
    assert "not found" in capsys.readouterr().out


# ── cmd_dataset_push ───────────────────────────────────────────────────────────


def test_cmd_dataset_push_creates_and_uploads(tmp_path, capsys):
    from langsmith import utils as langsmith_utils

    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    mock_client = MagicMock()
    mock_client.read_dataset.side_effect = langsmith_utils.LangSmithNotFoundError("x")
    mock_ds = MagicMock(id=uuid4())
    mock_client.create_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = []
    mock_client._headers = {}
    mock_client.request_with_retries.return_value = MagicMock()

    args = MagicMock()
    args.file = f
    args.remote = "new-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with patch("evaluate.langsmith_dataset.langsmith_utils") as mock_utils:
            mock_utils.LangSmithNotFoundError = langsmith_utils.LangSmithNotFoundError
            cmd_dataset_push(args)

    mock_client.create_dataset.assert_called_once()
    mock_client.create_example.assert_called_once()
    assert "Pushed 1" in capsys.readouterr().out


def test_cmd_dataset_push_skips_existing_examples(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    existing_ex = _make_remote_example(1)
    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [existing_ex]
    mock_client._headers = {}
    mock_client.request_with_retries.return_value = MagicMock()

    args = MagicMock()
    args.file = f
    args.remote = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with patch("evaluate.langsmith_dataset.langsmith_utils"):
            cmd_dataset_push(args)

    mock_client.create_example.assert_not_called()
    assert "0 new" in capsys.readouterr().out


def test_cmd_dataset_push_validation_failure_exits(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps({"metadata": {"scenario_id": 1}, "outputs": {}}) + "\n")

    args = MagicMock()
    args.file = f
    args.remote = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        with pytest.raises(SystemExit) as exc:
            cmd_dataset_push(args)
    assert exc.value.code == 1
    assert "Line 1" in capsys.readouterr().err


def test_cmd_dataset_push_duplicate_scenario_id_exits(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(
        json.dumps(_make_valid_record(1))
        + "\n"
        + json.dumps(_make_valid_record(1))
        + "\n"
    )

    mock_client = MagicMock()
    args = MagicMock()
    args.file = f
    args.remote = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit) as exc:
            cmd_dataset_push(args)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Line 2: duplicate scenario_id 1 (also on line 1)" in err
    mock_client.create_example.assert_not_called()


def test_cmd_dataset_push_distinct_scenario_ids_push_normally(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(
        json.dumps(_make_valid_record(1))
        + "\n"
        + json.dumps(_make_valid_record(2))
        + "\n"
    )

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = []
    mock_client._headers = {}
    mock_client.request_with_retries.return_value = MagicMock()

    args = MagicMock()
    args.file = f
    args.remote = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with patch("evaluate.langsmith_dataset.langsmith_utils"):
            cmd_dataset_push(args)

    assert mock_client.create_example.call_count == 2
    assert "Pushed 2" in capsys.readouterr().out


def test_cmd_dataset_push_unlabeled_records_are_not_duplicates(tmp_path, capsys):
    """Two records that both lack a parseable scenario_id are not duplicates of
    each other; the push reports a schema violation, not a duplicate."""
    f = tmp_path / "data.jsonl"
    unlabeled = {"metadata": {}, "inputs": {}, "outputs": {}}
    f.write_text(json.dumps(unlabeled) + "\n" + json.dumps(unlabeled) + "\n")

    mock_client = MagicMock()
    args = MagicMock()
    args.file = f
    args.remote = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit) as exc:
            cmd_dataset_push(args)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "scenario_id" in err
    assert "duplicate" not in err
    mock_client.create_example.assert_not_called()


# ── cmd_dataset_pull ───────────────────────────────────────────────────────────


def test_cmd_dataset_pull_writes_file(tmp_path, capsys):
    local = tmp_path / "out.jsonl"
    ex = _make_remote_example(1)
    ex.inputs = {"query": "q", "state": "OR", "city": None}
    ex.outputs = {"facts": [], "reference_conversation": []}

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [ex]

    args = MagicMock()
    args.file = local
    args.remote = "my-ds"
    args.force = True
    args.dry_run = False

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_pull(args)

    assert local.exists()
    records = _read_jsonl(local)
    assert len(records) == 1
    assert "Pulled 1" in capsys.readouterr().out


def test_cmd_dataset_pull_dry_run_does_not_write(tmp_path, capsys):
    local = tmp_path / "out.jsonl"

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [_make_remote_example(1)]

    args = MagicMock()
    args.file = local
    args.remote = "my-ds"
    args.force = True
    args.dry_run = True

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_pull(args)

    assert not local.exists()
    assert "Would pull" in capsys.readouterr().out


def test_cmd_dataset_pull_sorts_mixed_labeled_and_unlabeled(tmp_path, capsys):
    """A null or missing scenario_id must not crash the sort against int ids, and
    should be pulled after every labeled example, with a warning printed."""
    local = tmp_path / "out.jsonl"

    labeled = _make_remote_example(5)
    labeled.inputs = {"query": "q", "state": "OR", "city": None}
    labeled.outputs = {"facts": [], "reference_conversation": []}

    explicit_null = MagicMock()
    explicit_null.id = uuid4()
    explicit_null.metadata = {"scenario_id": None}
    explicit_null.inputs = {"query": "q2", "state": "OR", "city": None}
    explicit_null.outputs = {"facts": [], "reference_conversation": []}

    missing = MagicMock()
    missing.id = uuid4()
    missing.metadata = {}
    missing.inputs = {"query": "q3", "state": "OR", "city": None}
    missing.outputs = {"facts": [], "reference_conversation": []}

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [explicit_null, missing, labeled]

    args = MagicMock()
    args.file = local
    args.remote = "my-ds"
    args.force = True
    args.dry_run = False

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_pull(args)

    records = _read_jsonl(local)
    assert [r["metadata"].get("scenario_id") for r in records][0] == 5
    err = capsys.readouterr().err
    assert "2 example(s) have no integer scenario_id" in err


def test_cmd_dataset_pull_dirty_file_exits(tmp_path, capsys):
    local = tmp_path / "out.jsonl"
    local.write_text("{}")

    args = MagicMock()
    args.file = local
    args.force = False
    args.dry_run = False

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        with patch("evaluate.langsmith_dataset._git_is_clean", return_value=False):
            with pytest.raises(SystemExit) as exc:
                cmd_dataset_pull(args)
    assert exc.value.code == 1
    assert "uncommitted" in capsys.readouterr().err


# ── cmd_dataset_validate ───────────────────────────────────────────────────────


def test_cmd_dataset_validate_valid_file(tmp_path, capsys):
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record()) + "\n")

    args = MagicMock()
    args.file = f
    args.schema = DEFAULT_SCHEMA

    cmd_dataset_validate(args)
    assert "valid" in capsys.readouterr().out


def test_cmd_dataset_validate_invalid_file_exits(tmp_path, capsys):
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps({"metadata": {"scenario_id": 1}, "outputs": {}}) + "\n")

    args = MagicMock()
    args.file = f
    args.schema = DEFAULT_SCHEMA

    with pytest.raises(SystemExit) as exc:
        cmd_dataset_validate(args)
    assert exc.value.code == 1
    assert "Line 1" in capsys.readouterr().err


# ── cmd_dataset_merge ──────────────────────────────────────────────────────────


def test_cmd_dataset_merge_adds_new(tmp_path, capsys):
    f = tmp_path / "source.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = []
    mock_client._headers = {}
    mock_client.request_with_retries.return_value = MagicMock()

    args = MagicMock()
    args.source = f
    args.target = "target-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with patch("evaluate.langsmith_dataset.langsmith_utils"):
            cmd_dataset_merge(args)

    mock_client.create_example.assert_called_once()
    assert "Merged 1" in capsys.readouterr().out


def test_cmd_dataset_merge_skips_existing(tmp_path, capsys):
    f = tmp_path / "source.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [_make_remote_example(1)]
    mock_client._headers = {}
    mock_client.request_with_retries.return_value = MagicMock()

    args = MagicMock()
    args.source = f
    args.target = "target-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with patch("evaluate.langsmith_dataset.langsmith_utils"):
            cmd_dataset_merge(args)

    mock_client.create_example.assert_not_called()
    assert "0 new" in capsys.readouterr().out


def test_cmd_dataset_merge_validation_failure_exits(tmp_path, capsys):
    f = tmp_path / "source.jsonl"
    f.write_text(json.dumps({"metadata": {"scenario_id": 1}, "outputs": {}}) + "\n")

    args = MagicMock()
    args.source = f
    args.target = "target-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        with pytest.raises(SystemExit) as exc:
            cmd_dataset_merge(args)
    assert exc.value.code == 1
    assert "Line 1" in capsys.readouterr().err


# ── cmd_example_list ──────────────────────────────────────────────────────────


def test_cmd_example_list_shows_examples(capsys):
    ex = _make_remote_example(5)
    ex.inputs = {"query": "Is this legal?", "state": "OR", "city": None}

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [ex]

    args = MagicMock()
    args.dataset = "my-ds"
    args.no_header = True

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_list(args)

    out = capsys.readouterr().out
    assert "5" in out
    assert "Is this legal?" in out


# ── cmd_example_show ──────────────────────────────────────────────────────────


def test_cmd_example_show_local_found(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    record = _make_valid_record(7)
    f.write_text(json.dumps(record) + "\n")

    args = MagicMock()
    args.dataset = f
    args.scenario_id = 7

    cmd_example_show(args)

    out = capsys.readouterr().out
    assert '"scenario_id": 7' in out


def test_cmd_example_show_local_not_found_exits(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    args = MagicMock()
    args.dataset = f
    args.scenario_id = 99

    with pytest.raises(SystemExit) as exc:
        cmd_example_show(args)
    assert exc.value.code == 1
    assert "99" in capsys.readouterr().err


def test_cmd_example_show_remote(capsys):
    remote_ex = _make_remote_example(3)
    remote_ex.inputs = {"query": "q"}
    remote_ex.outputs = {"facts": []}

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [remote_ex]

    args = MagicMock()
    args.dataset = "my-remote-ds"
    args.scenario_id = 3

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_show(args)

    assert "scenario_id" in capsys.readouterr().out


# ── cmd_example_append ────────────────────────────────────────────────────────


def test_cmd_example_append_uploads_all(tmp_path, capsys):
    f = tmp_path / "new.jsonl"
    f.write_text(
        json.dumps(_make_valid_record(10))
        + "\n"
        + json.dumps(_make_valid_record(11))
        + "\n"
    )

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds

    args = MagicMock()
    args.file = f
    args.dataset = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_append(args)

    assert mock_client.create_example.call_count == 2
    assert "Appended 2" in capsys.readouterr().out


def test_cmd_example_append_validation_failure_exits(tmp_path, capsys):
    f = tmp_path / "bad.jsonl"
    f.write_text(json.dumps({"metadata": {"scenario_id": 1}, "outputs": {}}) + "\n")

    args = MagicMock()
    args.file = f
    args.dataset = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        with pytest.raises(SystemExit) as exc:
            cmd_example_append(args)
    assert exc.value.code == 1
    assert "Line 1" in capsys.readouterr().err


# ── cmd_example_remove ────────────────────────────────────────────────────────


def test_cmd_example_remove_found(capsys):
    ex = _make_remote_example(7)

    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = [ex]

    args = MagicMock()
    args.dataset = "my-ds"
    args.scenario_id = 7

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_remove(args)

    mock_client.delete_example.assert_called_once_with(ex.id)
    assert "Removed" in capsys.readouterr().out


def test_cmd_example_remove_not_found_exits(capsys):
    mock_client = MagicMock()
    mock_ds = MagicMock(id=uuid4())
    mock_client.read_dataset.return_value = mock_ds
    mock_client.list_examples.return_value = []

    args = MagicMock()
    args.dataset = "my-ds"
    args.scenario_id = 42

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit) as exc:
            cmd_example_remove(args)
    assert exc.value.code == 1
    assert "42" in capsys.readouterr().err


# ── cmd_example_update ────────────────────────────────────────────────────────


def test_cmd_example_update_applies_patch(tmp_path, capsys):
    record = _make_valid_record(3)
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(record) + "\n")

    remote_ex = _make_remote_example(3)

    args = MagicMock()
    args.file = f
    args.scenario_id = 3
    args.dataset = "my-dataset"

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [remote_ex]

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_update(args)

    assert "Updated example 3" in capsys.readouterr().out
    mock_client.update_example.assert_called_once_with(
        example_id=remote_ex.id,
        inputs=record["inputs"],
        outputs=record["outputs"],
        metadata=record["metadata"],
    )


def test_cmd_example_update_not_in_local_file_exits(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    args = MagicMock()
    args.file = f
    args.scenario_id = 99
    args.dataset = "my-dataset"

    with pytest.raises(SystemExit) as exc:
        cmd_example_update(args)
    assert exc.value.code == 1
    assert "99" in capsys.readouterr().err


def test_cmd_example_update_remote_lookup_rejects_bool_scenario_id(tmp_path, capsys):
    """A remote example with metadata.scenario_id=True must not be matched by
    args.scenario_id=1 (True == 1 in Python) the way a raw == comparison would."""
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    malformed = MagicMock()
    malformed.id = uuid4()
    malformed.metadata = {"scenario_id": True}

    args = MagicMock()
    args.file = f
    args.scenario_id = 1
    args.dataset = "my-dataset"

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [malformed]

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit) as exc:
            cmd_example_update(args)
    assert exc.value.code == 1
    mock_client.update_example.assert_not_called()


def test_cmd_example_update_not_in_remote_exits(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record(5)) + "\n")

    args = MagicMock()
    args.file = f
    args.scenario_id = 5
    args.dataset = "my-dataset"

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = []

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit) as exc:
            cmd_example_update(args)
    assert exc.value.code == 1
    assert "5" in capsys.readouterr().err


# ── _example_content_diff ────────────────────────────────────────────────────


def test_example_content_diff_identical():
    assert _example_content_diff(_make_scenario(), _make_scenario()) == []


def test_example_content_diff_inputs_differ():
    left = _make_scenario(query="old query")
    right = _make_scenario(query="new query")
    combined = "".join(_example_content_diff(left, right))
    assert "old query" in combined
    assert "new query" in combined
    assert "left/inputs" in combined
    assert "right/inputs" in combined


def test_example_content_diff_outputs_differ():
    left = {
        **_make_scenario(),
        "outputs": {"facts": ["fact A"], "reference_conversation": []},
    }
    right = {
        **_make_scenario(),
        "outputs": {"facts": ["fact B"], "reference_conversation": []},
    }
    combined = "".join(_example_content_diff(left, right))
    assert "fact A" in combined
    assert "fact B" in combined
    assert "left/outputs" in combined


def test_example_content_diff_metadata_differ():
    left = _make_scenario()
    right = {
        **_make_scenario(),
        "metadata": {"scenario_id": 1, "city": "Eugene", "state": "OR"},
    }
    combined = "".join(_example_content_diff(left, right))
    assert "left/metadata" in combined
    assert "Eugene" in combined


def test_example_content_diff_multiple_fields():
    left = _make_scenario(query="old")
    right = {
        **_make_scenario(query="new"),
        "outputs": {"facts": ["changed"], "reference_conversation": []},
    }
    combined = "".join(_example_content_diff(left, right))
    assert "left/inputs" in combined
    assert "left/outputs" in combined


# ── cmd_dataset_diff ──────────────────────────────────────────────────────────


def test_cmd_dataset_diff_no_differences(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record()) + "\n")

    args = MagicMock()
    args.left = f
    args.right = f

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        cmd_dataset_diff(args)

    assert "No differences." in capsys.readouterr().out


def test_cmd_dataset_diff_invalid_file_exits(tmp_path, capsys):
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps({"metadata": {"scenario_id": 1}, "outputs": {}}) + "\n")

    args = MagicMock()
    args.left = f
    args.right = f

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        with pytest.raises(SystemExit) as exc:
            cmd_dataset_diff(args)
    assert exc.value.code == 1
    assert "Line 1" in capsys.readouterr().err


def test_cmd_dataset_diff_existence_only(tmp_path, capsys):
    left_file = tmp_path / "left.jsonl"
    right_file = tmp_path / "right.jsonl"
    left_file.write_text(json.dumps(_make_valid_record(1)) + "\n")
    right_file.write_text(json.dumps(_make_valid_record(2)) + "\n")

    args = MagicMock()
    args.left = left_file
    args.right = right_file

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        cmd_dataset_diff(args)

    out = capsys.readouterr().out
    assert "< scenario_id=1" in out
    assert "> scenario_id=2" in out


def test_cmd_dataset_diff_content_change(tmp_path, capsys):
    left_record = _make_valid_record(1)
    right_record = _make_valid_record(1)
    right_record["inputs"]["query"] = "updated question"

    left_file = tmp_path / "left.jsonl"
    right_file = tmp_path / "right.jsonl"
    left_file.write_text(json.dumps(left_record) + "\n")
    right_file.write_text(json.dumps(right_record) + "\n")

    args = MagicMock()
    args.left = left_file
    args.right = right_file

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        cmd_dataset_diff(args)

    out = capsys.readouterr().out
    assert "~ scenario_id=1" in out
    assert "[content differs]" in out
    assert "updated question" in out


def test_cmd_dataset_diff_mixed(tmp_path, capsys):
    """Left-only, right-only, and content-changed scenarios all appear together."""
    only_left = _make_valid_record(1)
    changed_left = _make_valid_record(2)
    changed_right = _make_valid_record(2)
    changed_right["inputs"]["query"] = "changed"
    only_right = _make_valid_record(3)

    left_file = tmp_path / "left.jsonl"
    right_file = tmp_path / "right.jsonl"
    left_file.write_text(json.dumps(only_left) + "\n" + json.dumps(changed_left) + "\n")
    right_file.write_text(
        json.dumps(changed_right) + "\n" + json.dumps(only_right) + "\n"
    )

    args = MagicMock()
    args.left = left_file
    args.right = right_file

    with patch("evaluate.langsmith_dataset.make_client", return_value=MagicMock()):
        cmd_dataset_diff(args)

    out = capsys.readouterr().out
    assert "< scenario_id=1" in out
    assert "~ scenario_id=2" in out
    assert "> scenario_id=3" in out


def test_cmd_dataset_diff_reports_unlabeled_remote_examples(tmp_path, capsys):
    """A remote example with no scenario_id is reported, not raised on."""
    f = tmp_path / "right.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [
        _make_unlabeled_remote_example("hand written question"),
    ]

    args = MagicMock()
    args.left = "remote-ds"
    args.right = f

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_diff(args)

    out = capsys.readouterr().out
    assert "< (no scenario_id) hand written question" in out
    assert "> scenario_id=1" in out


def test_cmd_dataset_diff_unlabeled_alongside_labeled(tmp_path, capsys):
    """Labeled examples still diff normally when unlabeled ones are present."""
    f = tmp_path / "right.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    labeled = _make_remote_example(1)
    labeled.inputs = _make_valid_record(1)["inputs"]
    labeled.outputs = _make_valid_record(1)["outputs"]
    labeled.metadata = _make_valid_record(1)["metadata"]

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [
        labeled,
        _make_unlabeled_remote_example(),
    ]

    args = MagicMock()
    args.left = "remote-ds"
    args.right = f

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_dataset_diff(args)

    out = capsys.readouterr().out
    # scenario_id 1 matches on both sides, so only the unlabeled one is reported.
    assert "scenario_id=1" not in out
    assert "< (no scenario_id)" in out


def test_cmd_dataset_push_ignores_unlabeled_remote_examples(tmp_path, capsys):
    """Unlabeled remote examples cannot match a local scenario_id, so push proceeds."""
    f = tmp_path / "data.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [_make_unlabeled_remote_example()]
    mock_client._headers = {}
    mock_client.request_with_retries.return_value = MagicMock()

    args = MagicMock()
    args.file = f
    args.remote = "my-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with patch("evaluate.langsmith_dataset.langsmith_utils"):
            cmd_dataset_push(args)

    mock_client.create_example.assert_called_once()
    assert "Pushed 1" in capsys.readouterr().out


def test_cmd_dataset_merge_ignores_unlabeled_target_examples(tmp_path, capsys):
    f = tmp_path / "source.jsonl"
    f.write_text(json.dumps(_make_valid_record(1)) + "\n")

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [_make_unlabeled_remote_example()]
    mock_client._headers = {}
    mock_client.request_with_retries.return_value = MagicMock()

    args = MagicMock()
    args.source = f
    args.target = "target-ds"

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with patch("evaluate.langsmith_dataset.langsmith_utils"):
            cmd_dataset_merge(args)

    mock_client.create_example.assert_called_once()
    assert "Merged 1" in capsys.readouterr().out


def test_cmd_example_show_skips_unlabeled_remote_examples(tmp_path, capsys):
    """Unlabeled examples are passed over rather than crashing the lookup."""
    labeled = _make_remote_example(7)
    labeled.inputs = {"query": "q"}
    labeled.outputs = {"facts": [], "reference_conversation": []}

    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [
        _make_unlabeled_remote_example(),
        labeled,
    ]

    args = MagicMock()
    args.dataset = "remote-ds"
    args.scenario_id = 7

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_show(args)

    assert '"scenario_id": 7' in capsys.readouterr().out


def test_cmd_example_update_skips_unlabeled_local_records(tmp_path, capsys):
    """The local file is only warn-validated, so a stray record must not crash."""
    f = tmp_path / "data.jsonl"
    unlabeled = {"metadata": {}, "inputs": {}, "outputs": {}}
    f.write_text(
        json.dumps(unlabeled) + "\n" + json.dumps(_make_valid_record(3)) + "\n"
    )

    remote_ex = _make_remote_example(3)
    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = [remote_ex]

    args = MagicMock()
    args.file = f
    args.dataset = "remote-ds"
    args.scenario_id = 3
    args.dry_run = False

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_update(args)

    mock_client.update_example.assert_called_once()


# ── _query_preview / _adopt_* ──────────────────────────────────────────────


def test_query_preview_short_query_verbatim():
    assert _query_preview({"inputs": {"query": "short one"}}) == "short one"


def test_query_preview_empty():
    assert _query_preview({"inputs": {"query": ""}}) == "<empty query>"


def test_query_preview_non_string_query_does_not_crash():
    """inputs.query is schema-required to be a string, but adopt/diff run on
    UI-authored examples before they're schema-validated."""
    assert _query_preview({"inputs": {"query": None}}) == "<empty query>"
    assert _query_preview({"inputs": {"query": 42}}) == "42"


def test_scenario_id_partition_treats_non_int_as_unlabeled():
    """A non-int scenario_id (e.g. a stray string from hand-edited JSON) must not be
    trusted as a dict key downstream, so it's bucketed as unlabeled instead."""
    non_int = {"metadata": {"scenario_id": "7"}, "inputs": {}, "outputs": {}}
    by_id, unlabeled = ScenarioId.partition([_make_scenario(3), non_int])
    assert by_id == {3: _make_scenario(3)}
    assert unlabeled == [non_int]


def test_adopt_metadata_derives_tags_from_inputs():
    record = {"metadata": {}, "inputs": {"city": "Eugene", "state": "OR"}}
    assert _adopt_metadata(record, 12) == {
        "city": "Eugene",
        "tags": ["city-Eugene", "state-OR"],
        "state": "OR",
        "scenario_id": 12,
        "dataset_split": ["base"],
    }


def test_adopt_metadata_null_city_tagged_as_none():
    record = {"metadata": {}, "inputs": {"city": None, "state": "OR"}}
    meta = _adopt_metadata(record, 1)
    assert meta["city"] is None
    assert meta["tags"] == ["city-None", "state-OR"]


def test_adopt_metadata_preserves_existing_dataset_split():
    record = {"metadata": {"dataset_split": ["train"]}, "inputs": {"state": "OR"}}
    assert _adopt_metadata(record, 1)["dataset_split"] == ["train"]


def test_adopt_metadata_preserves_unknown_keys():
    """Metadata keys the UI already set that adoption doesn't compute should survive,
    not be dropped by rebuilding the dict from scratch."""
    record = {
        "metadata": {"reviewer": "jdoe", "notes": "flagged for follow-up"},
        "inputs": {"city": "Eugene", "state": "OR"},
    }
    meta = _adopt_metadata(record, 5)
    assert meta["reviewer"] == "jdoe"
    assert meta["notes"] == "flagged for follow-up"
    assert meta["scenario_id"] == 5


def test_adopt_warnings_flags_empty_query():
    record = {"inputs": {"query": "  "}, "outputs": {"reference_conversation": []}}
    assert any("query is empty" in w for w in _adopt_warnings(record))


def test_adopt_warnings_flags_blank_messages():
    record = {
        "inputs": {"query": "real question", "state": "OR"},
        "outputs": {
            "reference_conversation": [
                {"type": "human", "content": ""},
                {"type": "human", "content": "real question"},
            ]
        },
    }
    warnings = _adopt_warnings(record)
    assert len(warnings) == 1
    assert "1 reference_conversation message(s) have empty content" in warnings[0]


def test_adopt_warnings_handles_structured_content_without_crashing():
    """A message's content may be a list of content blocks (as real chat traces
    produce) rather than a plain string; this must not raise AttributeError."""
    record = {
        "inputs": {"query": "real question", "state": "OR"},
        "outputs": {
            "reference_conversation": [
                {"type": "ai", "content": [{"type": "text", "text": "an answer"}]},
                {"type": "ai", "content": [{"type": "text", "text": ""}]},
            ]
        },
    }
    warnings = _adopt_warnings(record)
    assert any(
        "1 reference_conversation message(s) have empty content" in w for w in warnings
    )


def test_adopt_warnings_clean_example():
    record = {
        "inputs": {"query": "q", "state": "OR"},
        "outputs": {"reference_conversation": [{"type": "human", "content": "q"}]},
    }
    assert _adopt_warnings(record) == []


def test_adopt_warnings_flags_non_list_reference_conversation():
    """A malformed (non-list) reference_conversation warns instead of crashing —
    this is exactly the kind of unvalidated UI-authored content the function
    exists to flag."""
    record = {
        "inputs": {"query": "q", "state": "OR"},
        "outputs": {"reference_conversation": "oops not a list"},
    }
    warnings = _adopt_warnings(record)
    assert any("reference_conversation is not a list" in w for w in warnings)


def test_adopt_warnings_flags_schema_invalid_metadata():
    """A missing/invalid state (never a valid enum value) surfaces as a warning."""
    record = {
        "inputs": {"query": "q"},
        "outputs": {"reference_conversation": [{"type": "human", "content": "q"}]},
    }
    warnings = _adopt_warnings(record)
    assert any("schema-invalid" in w for w in warnings)


# ── cmd_example_adopt ─────────────────────────────────────────────────────────


def _adopt_client(examples):
    mock_client = MagicMock()
    mock_client.read_dataset.return_value = MagicMock(id=uuid4())
    mock_client.list_examples.return_value = examples
    return mock_client


def _adopt_args(**overrides):
    args = MagicMock()
    args.dataset = "my-ds"
    args.start_id = None
    args.dry_run = False
    for k, v in overrides.items():
        setattr(args, k, v)
    return args


def test_cmd_example_adopt_assigns_next_ids_in_creation_order(capsys):
    labeled = _make_remote_example(6)
    labeled.inputs = {"query": "old", "city": None, "state": "OR"}
    labeled.outputs = {}
    labeled.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

    newer = _make_unlabeled_remote_example(
        "second", created_at=datetime(2026, 3, 1, tzinfo=timezone.utc)
    )
    older = _make_unlabeled_remote_example(
        "first", created_at=datetime(2026, 2, 1, tzinfo=timezone.utc)
    )

    mock_client = _adopt_client([labeled, newer, older])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_adopt(_adopt_args())

    assigned = {
        c.kwargs["example_id"]: c.kwargs["metadata"]["scenario_id"]
        for c in mock_client.update_example.call_args_list
    }
    assert assigned == {older.id: 7, newer.id: 8}
    out = capsys.readouterr().out
    assert "Assigned scenario_id=7: first" in out
    assert "Assigned scenario_id=8: second" in out
    assert "Assigned 2 scenario_id(s)" in out


def test_cmd_example_adopt_leaves_labeled_examples_alone(capsys):
    labeled = _make_remote_example(3)
    labeled.inputs = {"query": "q", "city": None, "state": "OR"}
    labeled.outputs = {}
    labeled.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

    mock_client = _adopt_client([labeled])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_adopt(_adopt_args())

    mock_client.update_example.assert_not_called()
    assert "No unlabeled examples" in capsys.readouterr().out


def test_cmd_example_adopt_dry_run_writes_nothing(capsys):
    mock_client = _adopt_client([_make_unlabeled_remote_example()])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_adopt(_adopt_args(dry_run=True))

    mock_client.update_example.assert_not_called()
    out = capsys.readouterr().out
    assert "Would assign scenario_id=0" in out
    assert "dataset pull" not in out


def test_cmd_example_adopt_honours_start_id(capsys):
    mock_client = _adopt_client([_make_unlabeled_remote_example()])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_adopt(_adopt_args(start_id=42))

    meta = mock_client.update_example.call_args.kwargs["metadata"]
    assert meta["scenario_id"] == 42


def test_cmd_example_adopt_start_id_collision_aborts(capsys):
    """A --start-id that would reuse an existing scenario_id must fail loudly,
    before writing anything, rather than silently overwriting that example."""
    labeled = _make_remote_example(42)
    labeled.inputs = {"query": "q", "city": None, "state": "OR"}
    labeled.outputs = {}
    labeled.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)

    mock_client = _adopt_client([labeled, _make_unlabeled_remote_example()])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        with pytest.raises(SystemExit):
            cmd_example_adopt(_adopt_args(start_id=42))

    mock_client.update_example.assert_not_called()
    assert "collide" in capsys.readouterr().err


def test_cmd_example_adopt_writes_metadata_only(capsys):
    """Inputs and outputs are never touched, only metadata."""
    ex = _make_unlabeled_remote_example(city=None)
    mock_client = _adopt_client([ex])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_adopt(_adopt_args())

    kwargs = mock_client.update_example.call_args.kwargs
    assert set(kwargs) == {"example_id", "metadata"}
    assert kwargs["metadata"]["tags"] == ["city-None", "state-OR"]


def test_cmd_example_adopt_warns_on_suspect_content(capsys):
    ex = _make_unlabeled_remote_example(query="")
    ex.outputs = {"reference_conversation": [{"type": "human", "content": ""}]}
    mock_client = _adopt_client([ex])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_adopt(_adopt_args())

    err = capsys.readouterr().err
    assert "inputs.query is empty" in err
    assert "have empty content" in err
    # The example is still adopted; the warning is advisory.
    mock_client.update_example.assert_called_once()


def test_cmd_example_adopt_tolerates_missing_created_at(capsys):
    ex = _make_unlabeled_remote_example()
    ex.created_at = None
    mock_client = _adopt_client([ex])
    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        cmd_example_adopt(_adopt_args())

    mock_client.update_example.assert_called_once()


def test_build_parser_example_adopt_defaults():
    args = build_parser().parse_args(["example", "adopt"])
    assert args.func is cmd_example_adopt
    assert args.dataset == "tenant-legal-qa-scenarios"
    assert args.start_id is None
    assert args.dry_run is False


def test_build_parser_example_adopt_flags():
    args = build_parser().parse_args(
        ["example", "adopt", "other-ds", "--start-id", "9", "--dry-run"]
    )
    assert args.dataset == "other-ds"
    assert args.start_id == 9
    assert args.dry_run is True


# ── property-based tests ───────────────────────────────────────────────────────

# JSON-serializable values: booleans must come before integers in st.one_of
# because bool is a subclass of int and Hypothesis would otherwise generate
# True/False as integers.
#
# Surrogate characters (Unicode category Cs, U+D800–U+DFFF) are excluded from
# all text strategies: json.dumps raises UnicodeEncodeError for lone surrogates,
# so they would abort the test before reaching the assertion.
_json_text = st.text(alphabet=st.characters(blacklist_categories=("Cs",)))
_json_primitive = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    st.floats(allow_nan=False, allow_infinity=False),
    _json_text,
)
_json_value = st.recursive(
    _json_primitive,
    lambda children: st.one_of(
        st.lists(children),
        st.dictionaries(_json_text, children),
    ),
    max_leaves=10,
)
# Use a direct dict strategy rather than filtering _json_value, which would
# reject most generated values (primitives/lists) and trigger filter_too_much.
_json_dict = st.dictionaries(_json_text, _json_value)


@pytest.mark.property
@given(records=st.lists(_json_dict, max_size=20))
@settings(max_examples=200)
def test_read_jsonl_roundtrip(records):
    """Any list of dicts written as JSONL should parse back to the same list."""
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl", delete=False) as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in records))
        tmp = Path(fh.name)
    try:
        assert _read_jsonl(tmp) == records
    finally:
        tmp.unlink()


@pytest.mark.property
@given(
    before=st.text(alphabet=st.characters(exclude_characters="<>")),
    rubric=st.text(alphabet=st.characters(exclude_characters="<>")),
    after=st.text(alphabet=st.characters(exclude_characters="<>")),
)
def test_extract_rubric_roundtrip(before, rubric, after):
    """Any text wrapped in <Rubric> tags should be extractable."""
    text = f"{before}<Rubric>\n{rubric}\n</Rubric>{after}"
    result = _extract_rubric(text)
    assert result == rubric.strip() + "\n"


@pytest.mark.property
@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",))))
def test_local_or_remote_classification(value):
    """Strings ending in .jsonl always return Path; all others return str."""
    result = local_or_remote(value)
    if value.endswith(".jsonl"):
        assert isinstance(result, Path)
    else:
        assert isinstance(result, str)


# ── _experiment_scores ─────────────────────────────────────────────────────────


def _query_result(runs: list[Any]) -> MagicMock:
    """Return an async iterable like the SDK paginator."""
    result = MagicMock()
    result.__aiter__.return_value = runs
    return result


def test_experiment_results_follows_smithdb_cursor_and_keeps_older_runs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    project_id = uuid4()
    start = datetime.now(timezone.utc) - timedelta(days=60)
    project = TracerSessionResult(
        id=project_id, tenant_id=uuid4(), reference_dataset_id=None, start_time=start
    )
    requests: list[dict[str, Any]] = []

    async def send(request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        assert request.url.path == "/api/v2/runs/query"
        payload = json.loads(request.content)
        requests.append(payload)
        item = {
            "id": str(len(requests)),
            "inputs": {"query": "example"},
            "outputs": {"answer": "ok"},
            "feedback_stats": {"tone": {"avg": 0.5}},
        }
        page = {"items": [item]}
        if len(requests) == 1:
            page["next_cursor"] = "next"
        return httpx2.Response(200, request=request, json=page)

    client = Client(
        api_key="test",
        api_url="https://example.invalid",
        info={"version": "0.18.0"},
        auto_batch_tracing=False,
    )
    with (
        patch("evaluate.langsmith_dataset.make_client", return_value=client),
        patch.object(Client, "read_project", return_value=project),
        patch.object(httpx2.AsyncClient, "send", side_effect=send),
    ):
        cmd_experiment_results(MagicMock(experiment="test"))

    first, second = requests
    assert first["is_root"] is True
    assert first["project_ids"] == [str(project_id)]
    assert datetime.fromisoformat(first["min_start_time"]) == start - timedelta(hours=1)
    # Without an upper bound past "now", a fast local clock hides the newest runs.
    assert datetime.fromisoformat(first["max_start_time"]) > datetime.now(timezone.utc)
    assert set(first["selects"]) == {"ID", "INPUTS", "OUTPUTS", "FEEDBACK_STATS"}
    assert second == {**first, "cursor": "next"}
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["run_id"] for row in rows] == ["1", "2"]
    assert rows[1]["feedback"] == {"tone": {"avg": 0.5}}


def test_missing_project_timestamp_uses_retention_window() -> None:
    client = MagicMock()
    client.read_project.return_value = TracerSessionResult(
        id=uuid4(), tenant_id=uuid4(), reference_dataset_id=None
    )
    client.runs.query.return_value = _query_result([])
    window = timedelta(days=RETENTION_DAYS)
    before = datetime.now(timezone.utc) - window
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_show(MagicMock(experiment="test"))
    since = client.runs.query.call_args.kwargs["min_start_time"]
    assert before <= since <= datetime.now(timezone.utc) - window


def test_experiment_results_distinguishes_empty_and_missing_feedback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = MagicMock()
    client.runs.query.return_value = _query_result(
        [Run(id="one", feedback_stats={}), Run(id="two")]
    )
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_results(MagicMock(experiment="test"))
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["feedback"] for row in rows] == [{}, None]


def _make_run(run_id=None, example_id=None, query=None):
    r = MagicMock()
    r.id = run_id or uuid4()
    r.reference_example_id = example_id or uuid4()
    r.inputs = {"query": query or ""}
    return r


def _make_example(example_id, scenario_id):
    ex = MagicMock()
    ex.id = example_id
    ex.metadata = {"scenario_id": scenario_id}
    return ex


def _make_feedback(run_id, key, score):
    fb = MagicMock()
    fb.run_id = run_id
    fb.key = key
    fb.score = score
    return fb


def test_experiment_scores_no_runs():
    client = MagicMock()
    count, scores = _experiment_scores(client, [])
    assert count == 0
    assert scores == {}


def test_experiment_scores_aggregates_mean_and_pstdev():
    run = _make_run()
    client = MagicMock()
    client.list_feedback.return_value = [
        _make_feedback(run.id, "legal correctness", 1.0),
        _make_feedback(run.id, "legal correctness", 0.5),
        _make_feedback(run.id, "legal correctness", 0.5),
    ]
    count, scores = _experiment_scores(client, [run])
    assert count == 1
    mean, std = scores["legal correctness"]
    assert round(mean, 4) == round(2.0 / 3.0, 4)
    assert std > 0


def test_experiment_scores_ignores_none_score():
    run = _make_run()
    client = MagicMock()
    client.list_feedback.return_value = [
        _make_feedback(run.id, "tone", None),
        _make_feedback(run.id, "tone", 1.0),
    ]
    _, scores = _experiment_scores(client, [run])
    mean, _ = scores["tone"]
    assert mean == 1.0


def test_experiment_scores_multiple_evaluator_keys():
    run = _make_run()
    client = MagicMock()
    client.list_feedback.return_value = [
        _make_feedback(run.id, "legal correctness", 1.0),
        _make_feedback(run.id, "tone", 0.5),
    ]
    _, scores = _experiment_scores(client, [run])
    assert set(scores.keys()) == {"legal correctness", "tone"}


# ── cmd_experiment_show ────────────────────────────────────────────────────────


def _make_project(proj_name: str, proj_id: str = "proj-id"):
    """MagicMock project with a real .name attribute (name= is reserved in MagicMock)."""
    p = MagicMock()
    p.name = proj_name
    p.id = proj_id
    p.start_time = None
    p.end_time = None
    return p


def test_cmd_experiment_show_outputs_json(capsys):
    run = _make_run()
    mock_client = MagicMock()
    mock_client.read_project.return_value = _make_project("my-exp")
    mock_client.runs.query.return_value = _query_result([run])
    mock_client.list_feedback.return_value = [
        _make_feedback(run.id, "legal correctness", 1.0),
    ]

    with patch("evaluate.langsmith_dataset.make_client", return_value=mock_client):
        args = MagicMock(experiment="my-exp")
        cmd_experiment_show(args)

    out = json.loads(capsys.readouterr().out)
    assert out["run_count"] == 1
    assert "legal correctness" in out["feedback_stats"]
    assert "mean" in out["feedback_stats"]["legal correctness"]
    assert "std" in out["feedback_stats"]["legal correctness"]


# ── cmd_experiment_compare ─────────────────────────────────────────────────────


def _mock_client_for_compare(runs1, feedback1, runs2, feedback2):
    """Return a client whose run queries and feedback alternate between two experiments."""
    client = MagicMock()
    client.read_project.side_effect = [_make_project("exp-A"), _make_project("exp-B")]
    client.runs.query.side_effect = [_query_result(runs1), _query_result(runs2)]
    client.list_feedback.side_effect = [feedback1, feedback2]
    return client


def test_cmd_experiment_compare_shows_run_counts(capsys):
    r1, r2 = _make_run(), _make_run()
    client = _mock_client_for_compare(
        [r1],
        [_make_feedback(r1.id, "tone", 1.0)],
        [r2],
        [_make_feedback(r2.id, "tone", 0.5)],
    )
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        args = MagicMock(experiment1="exp-A", experiment2="exp-B")
        cmd_experiment_compare(args)

    out = capsys.readouterr().out
    assert "runs" in out
    assert "1" in out


def test_cmd_experiment_compare_shows_evaluator_scores(capsys):
    r1, r2 = _make_run(), _make_run()
    client = _mock_client_for_compare(
        [r1],
        [_make_feedback(r1.id, "legal correctness", 1.0)],
        [r2],
        [_make_feedback(r2.id, "legal correctness", 0.5)],
    )
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        args = MagicMock(experiment1="exp-A", experiment2="exp-B")
        cmd_experiment_compare(args)

    out = capsys.readouterr().out
    assert "legal correctness" in out
    assert "100.0%" in out
    assert "50.0%" in out


def test_cmd_experiment_compare_shows_sigma(capsys):
    r1, r2 = _make_run(), _make_run()
    client = _mock_client_for_compare(
        [r1],
        [_make_feedback(r1.id, "tone", 1.0), _make_feedback(r1.id, "tone", 0.5)],
        [r2],
        [_make_feedback(r2.id, "tone", 1.0)],
    )
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        args = MagicMock(experiment1="exp-A", experiment2="exp-B")
        cmd_experiment_compare(args)

    assert "σ=" in capsys.readouterr().out


def test_cmd_experiment_compare_missing_key_shows_dash(capsys):
    r1, r2 = _make_run(), _make_run()
    client = _mock_client_for_compare(
        [r1],
        [_make_feedback(r1.id, "legal correctness", 1.0)],
        [r2],
        [],  # exp-B has no feedback
    )
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        args = MagicMock(experiment1="exp-A", experiment2="exp-B")
        cmd_experiment_compare(args)

    assert "—" in capsys.readouterr().out


# ── cmd_experiment_stats ────────────────────────────────────────────────────────


def _mock_client_for_stats(runs, feedback, examples):
    """Build a mock LangSmith client for cmd_experiment_stats tests."""
    client = MagicMock()
    p = MagicMock()
    p.id = "proj-id"
    client.read_project.return_value = p
    client.runs.query.return_value = _query_result(runs)
    client.list_feedback.return_value = iter(feedback)
    client.list_examples.return_value = iter(examples)
    return client


def test_cmd_experiment_stats_no_runs(capsys):
    """Stats command prints a message and exits cleanly when no runs exist."""
    client = _mock_client_for_stats([], [], [])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_stats(MagicMock(experiment="exp", evaluator=[]))
    assert "No runs found" in capsys.readouterr().out


def test_cmd_experiment_stats_sorted_by_scenario_id(capsys):
    """Scenarios appear sorted by scenario_id, not insertion order."""
    ex_id_a, ex_id_b = uuid4(), uuid4()
    r_a = _make_run(example_id=ex_id_a, query="question A")
    r_b = _make_run(example_id=ex_id_b, query="question B")
    fb_a = _make_feedback(r_a.id, "tone", 1.0)
    fb_b = _make_feedback(r_b.id, "tone", 0.5)
    # example B has lower scenario_id (3) than example A (7) — B should sort first.
    examples = [_make_example(ex_id_a, 7), _make_example(ex_id_b, 3)]

    client = _mock_client_for_stats([r_b, r_a], [fb_b, fb_a], examples)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_stats(MagicMock(experiment="exp", evaluator=[]))

    out = capsys.readouterr().out
    # S1 should correspond to scenario_id=3 (question B), S2 to scenario_id=7 (question A).
    assert out.index("question B") < out.index("question A")


def test_cmd_experiment_stats_label_includes_scenario_id(capsys):
    """Each scenario label includes the dataset scenario_id in brackets."""
    ex_id = uuid4()
    run = _make_run(example_id=ex_id, query="Can my landlord enter?")
    fb = _make_feedback(run.id, "tone", 1.0)
    examples = [_make_example(ex_id, 42)]

    client = _mock_client_for_stats([run], [fb], examples)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_stats(MagicMock(experiment="exp", evaluator=[]))

    assert "S42" in capsys.readouterr().out


def test_cmd_experiment_stats_evaluator_filter(capsys):
    """The --evaluator flag restricts which evaluator tables are printed."""
    ex_id = uuid4()
    run = _make_run(example_id=ex_id, query="eviction question")
    feedback = [
        _make_feedback(run.id, "tone", 1.0),
        _make_feedback(run.id, "legal correctness", 0.5),
    ]
    examples = [_make_example(ex_id, 1)]

    client = _mock_client_for_stats([run], feedback, examples)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_stats(MagicMock(experiment="exp", evaluator=["tone"]))

    out = capsys.readouterr().out
    assert "tone" in out
    assert "legal correctness" not in out


# ── cmd_run_exemplars ──────────────────────────────────────────────────────────


def _mock_client_for_exemplars(runs, feedback, examples):
    """Build a mock LangSmith client for cmd_run_exemplars tests."""
    client = MagicMock()
    p = MagicMock()
    p.id = "proj-id"
    client.read_project.return_value = p
    client.runs.query.return_value = _query_result(runs)
    client.list_feedback.return_value = iter(feedback)
    client.list_examples.return_value = iter(examples)
    return client


def test_cmd_run_exemplars_no_runs(capsys):
    """Prints a message and exits cleanly when no runs exist."""
    client = _mock_client_for_exemplars([], [], [])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_exemplars(
            MagicMock(
                experiment="exp",
                scenario_id=1,
                evaluator="legal correctness",
                no_header=False,
            )
        )
    assert "No runs found" in capsys.readouterr().out


def test_cmd_run_exemplars_no_runs_for_scenario(capsys):
    """Prints a message when no runs match the requested scenario_id."""
    ex_id = uuid4()
    run = _make_run(example_id=ex_id)
    example = _make_example(ex_id, scenario_id=2)
    feedback = [_make_feedback(run.id, "legal correctness", 1.0)]
    client = _mock_client_for_exemplars([run], feedback, [example])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_exemplars(
            MagicMock(
                experiment="exp",
                scenario_id=99,
                evaluator="legal correctness",
                no_header=False,
            )
        )
    assert "No runs found for scenario_id=99" in capsys.readouterr().out


def test_cmd_run_exemplars_filters_to_scenario(capsys):
    """Only runs belonging to the requested scenario_id appear in output."""
    ex_id_a, ex_id_b = uuid4(), uuid4()
    run_a = _make_run(example_id=ex_id_a, query="scenario 1 question")
    run_b = _make_run(example_id=ex_id_b, query="scenario 2 question")
    examples = [_make_example(ex_id_a, 1), _make_example(ex_id_b, 2)]
    feedback = [
        _make_feedback(run_a.id, "legal correctness", 0.5),
        _make_feedback(run_b.id, "legal correctness", 1.0),
    ]
    client = _mock_client_for_exemplars([run_a, run_b], feedback, examples)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_exemplars(
            MagicMock(
                experiment="exp",
                scenario_id=1,
                evaluator="legal correctness",
                no_header=True,
            )
        )
    out = capsys.readouterr().out
    assert "scenario 1 question" in out
    assert "scenario 2 question" not in out


def test_cmd_run_exemplars_sorted_worst_to_best(capsys):
    """Runs are printed sorted from lowest to highest evaluator score."""
    ex_id = uuid4()
    run_low = _make_run(example_id=ex_id, query="low score run")
    run_high = _make_run(example_id=ex_id, query="high score run")
    example = _make_example(ex_id, 1)
    feedback = [
        _make_feedback(run_low.id, "legal correctness", 0.0),
        _make_feedback(run_high.id, "legal correctness", 1.0),
    ]
    # Pass high-score run first to confirm sorting is not insertion order.
    client = _mock_client_for_exemplars([run_high, run_low], feedback, [example])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_exemplars(
            MagicMock(
                experiment="exp",
                scenario_id=1,
                evaluator="legal correctness",
                no_header=True,
            )
        )
    out = capsys.readouterr().out
    assert out.index("low score run") < out.index("high score run")


def test_cmd_run_exemplars_missing_feedback_shows_na(capsys):
    """A run with no feedback for the requested evaluator shows 'N/A' as the score."""
    ex_id = uuid4()
    run = _make_run(example_id=ex_id, query="unevaluated run")
    example = _make_example(ex_id, 1)
    client = _mock_client_for_exemplars([run], [], [example])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_exemplars(
            MagicMock(
                experiment="exp",
                scenario_id=1,
                evaluator="legal correctness",
                no_header=True,
            )
        )
    assert "N/A" in capsys.readouterr().out


def test_cmd_run_exemplars_truncates_long_query(capsys):
    """Queries longer than 60 characters are truncated with an ellipsis."""
    ex_id = uuid4()
    long_query = "A" * 70
    run = _make_run(example_id=ex_id, query=long_query)
    example = _make_example(ex_id, 1)
    feedback = [_make_feedback(run.id, "legal correctness", 0.5)]
    client = _mock_client_for_exemplars([run], feedback, [example])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_exemplars(
            MagicMock(
                experiment="exp",
                scenario_id=1,
                evaluator="legal correctness",
                no_header=True,
            )
        )
    out = capsys.readouterr().out
    assert "…" in out
    assert long_query not in out


def test_cmd_run_exemplars_no_header_suppresses_headers(capsys):
    """The --no-header flag omits the column header row."""
    ex_id = uuid4()
    run = _make_run(example_id=ex_id, query="question")
    example = _make_example(ex_id, 1)
    feedback = [_make_feedback(run.id, "legal correctness", 1.0)]
    client = _mock_client_for_exemplars([run], feedback, [example])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_exemplars(
            MagicMock(
                experiment="exp",
                scenario_id=1,
                evaluator="legal correctness",
                no_header=True,
            )
        )
    assert "RUN UUID" not in capsys.readouterr().out


# ── cmd_run_show ───────────────────────────────────────────────────────────────


def test_cmd_run_show_single_uuid(capsys):
    """Prints JSON for a single run UUID."""
    run_id = uuid4()
    mock_run = MagicMock()
    mock_run.id = run_id
    mock_run.name = "Target"
    mock_run.status = "SUCCESS"
    mock_run.inputs = {"query": "test"}
    mock_run.outputs = {"answer": "42"}
    mock_run.error = None

    client = MagicMock()
    client.read_project.return_value = _make_project("test")
    client.runs.retrieve = AsyncMock(return_value=mock_run)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_show(
            build_parser().parse_args(
                ["runs", "show", "--project", "test", str(run_id)]
            )
        )
    client.read_project.assert_called_once_with(project_name="test")
    client.runs.retrieve.assert_awaited_once_with(
        str(run_id),
        project_id="proj-id",
        selects=["ID", "NAME", "STATUS", "INPUTS", "OUTPUTS", "ERROR"],
    )

    out = json.loads(capsys.readouterr().out)
    assert out["id"] == str(run_id)
    assert out["status"] == "success"
    assert out["name"] == "Target"
    assert out["inputs"] == {"query": "test"}


def test_cmd_run_show_multiple_uuids(capsys):
    """Prints one JSON object per UUID when multiple are given."""
    id_a, id_b = uuid4(), uuid4()

    def _mock_retrieve(run_id: str, **kwargs: Any) -> MagicMock:
        r = MagicMock()
        r.id = run_id
        r.name = f"run-{run_id}"
        r.status = "success"
        r.inputs = {}
        r.outputs = {}
        r.error = None
        return r

    client = MagicMock()
    project_id = str(uuid4())
    client.read_project.return_value = _make_project("test", project_id)
    client.runs.retrieve = AsyncMock(side_effect=_mock_retrieve)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_show(MagicMock(project=project_id, run_id=[str(id_a), str(id_b)]))

    output = capsys.readouterr().out
    assert output.index(str(id_a)) < output.index(str(id_b))
    client.read_project.assert_called_once_with(project_id=project_id)
    assert client.runs.retrieve.await_count == 2
    assert all(
        call.kwargs["project_id"] == project_id
        for call in client.runs.retrieve.await_args_list
    )


# ── cmd_run_trace ──────────────────────────────────────────────────────────────


def _make_trace_run(
    name: str = "root", run_type: str = "chain", status: str = "success"
) -> MagicMock:
    """Build a minimal mock run for cmd_run_trace tests."""
    r = MagicMock()
    r.name = name
    r.run_type = run_type.upper()
    r.status = status.upper()
    r.id = str(uuid4())
    r.trace_id = r.id
    r.parent_run_ids = []
    r.inputs = {}
    r.outputs = {}
    return r


def _trace_client(run: MagicMock, *items: MagicMock) -> MagicMock:
    client = MagicMock()
    client.read_project.return_value = _make_project("test")
    client.runs.retrieve = AsyncMock(return_value=run)
    client.traces.list_runs = AsyncMock(return_value=MagicMock(items=list(items)))
    return client


def test_cmd_run_trace_non_verbose_prints_name_and_type(capsys):
    """Without --verbose, only the name, run_type, and status are printed."""
    run = _make_trace_run(name="my-chain", run_type="chain", status="success")
    client = _trace_client(run)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_trace(MagicMock(project="test", run_id=str(uuid4()), verbose=False))
    out = capsys.readouterr().out
    assert "my-chain" in out
    assert "chain" in out
    assert "success" in out


def test_cmd_run_trace_non_verbose_omits_inputs_outputs(capsys):
    """Without --verbose, tool inputs/outputs are not printed."""
    tool_run = _make_trace_run(name="retrieve", run_type="tool", status="success")
    tool_run.inputs = {"query": "eviction notice"}
    tool_run.outputs = {"output": "ORS 90.394 text"}
    client = _trace_client(tool_run)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_trace(MagicMock(project="test", run_id=str(uuid4()), verbose=False))
    out = capsys.readouterr().out
    assert "eviction notice" not in out
    assert "ORS 90.394" not in out


def test_cmd_run_trace_verbose_prints_tool_inputs(capsys):
    """With --verbose, tool run inputs are printed with 'in' prefix."""
    tool_run = _make_trace_run(name="retrieve", run_type="tool", status="success")
    tool_run.inputs = {"query": "eviction notice"}
    tool_run.outputs = {"output": "ORS 90.394 text"}
    client = _trace_client(tool_run)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_trace(MagicMock(project="test", run_id=str(uuid4()), verbose=True))
    out = capsys.readouterr().out
    assert "in  query" in out
    assert "eviction notice" in out


def test_cmd_run_trace_verbose_prints_tool_output(capsys):
    """With --verbose, tool run output is printed with 'out' prefix."""
    tool_run = _make_trace_run(name="retrieve", run_type="tool", status="success")
    tool_run.inputs = {}
    tool_run.outputs = {"output": "ORS 90.394 text"}
    client = _trace_client(tool_run)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_trace(MagicMock(project="test", run_id=str(uuid4()), verbose=True))
    out = capsys.readouterr().out
    assert "out" in out
    assert "ORS 90.394 text" in out


def test_cmd_run_trace_verbose_prints_llm_generation(capsys):
    """With --verbose, LLM run output generations are printed."""
    llm_run = _make_trace_run(name="ChatVertexAI", run_type="llm", status="success")
    llm_run.inputs = {}
    llm_run.outputs = {
        "generations": [[{"text": "You are protected under ORS 90.453."}]]
    }
    client = _trace_client(llm_run)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_trace(MagicMock(project="test", run_id=str(uuid4()), verbose=True))
    out = capsys.readouterr().out
    assert "ORS 90.453" in out


def test_cmd_run_trace_verbose_recurses_into_child_runs(capsys):
    """With --verbose, child runs are printed indented below the parent."""
    child = _make_trace_run(name="child-tool", run_type="tool", status="success")
    child.inputs = {"query": "child input"}
    child.outputs = {"output": "child output"}
    root = _make_trace_run(name="unrelated-root")
    parent = _make_trace_run(name="parent-chain")
    parent.trace_id = root.id
    parent.parent_run_ids = [root.id]
    child.parent_run_ids = [root.id, parent.id]
    grandchild = _make_trace_run(name="nested")
    grandchild.parent_run_ids = [root.id, parent.id, child.id]
    sibling = _make_trace_run(name="unrelated-sibling")
    sibling.parent_run_ids = [root.id]
    client = _trace_client(parent, root, parent, sibling, grandchild, child)
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_run_trace(
            build_parser().parse_args(
                ["runs", "trace", parent.id, "--project", "test", "--verbose"]
            )
        )
    request = client.traces.list_runs.await_args
    assert request.args == (root.id,)
    assert request.kwargs["project_id"] == "proj-id"
    assert {"PARENT_RUN_IDS", "INPUTS", "OUTPUTS"} <= set(request.kwargs["selects"])
    out = capsys.readouterr().out
    assert out.startswith("parent-chain")
    assert "\n  child-tool" in out
    assert "\n    nested" in out
    assert "child input" in out
    assert "unrelated" not in out


# ── _collect_experiment_traces ────────────────────────────────────────────────


def _make_root_run(run_id, example_id):
    run = MagicMock()
    run.id = run_id
    run.reference_example_id = example_id
    run.start_time = None
    return run


def _make_tool_run(trace_id, output_text, query="q"):
    run = MagicMock()
    run.trace_id = trace_id
    run.inputs = {"query": query}
    run.outputs = {"output": output_text}
    return run


def test_collect_tool_responses_groups_by_run():
    """Responses are grouped under their root run ID, tagged with the example ID."""
    root_id = uuid4()
    example_id = uuid4()
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = map(
        _query_result,
        [
            [_make_root_run(root_id, example_id)],
            [_make_tool_run(root_id, "ORS 90.425 text here")],
        ],
    )
    result = _collect_experiment_traces(client, "exp-name").runs_by_id
    roots, tools = client.runs.query.call_args_list
    assert roots.kwargs["is_root"] is True
    assert tools.kwargs["run_type"] == "TOOL"
    assert "is_root" not in tools.kwargs
    assert {"TRACE_ID", "INPUTS", "OUTPUTS"} <= set(tools.kwargs["selects"])
    assert str(root_id) in result
    assert result[str(root_id)]["example_id"] == str(example_id)
    assert result[str(root_id)]["responses"] == ["ORS 90.425 text here"]


def test_collect_tool_responses_multiple_calls_same_run():
    """Multiple tool calls within the same repetition are all collected."""
    root_id = uuid4()
    example_id = uuid4()
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = map(
        _query_result,
        [
            [_make_root_run(root_id, example_id)],
            [
                _make_tool_run(root_id, "first response"),
                _make_tool_run(root_id, "second response"),
            ],
        ],
    )
    result = _collect_experiment_traces(client, "exp-name").runs_by_id
    assert len(result[str(root_id)]["responses"]) == 2


def test_collect_tool_responses_separates_repetitions_of_same_example():
    """Two repetitions of the same example are kept as distinct entries."""
    root_id_a = uuid4()
    root_id_b = uuid4()
    example_id = uuid4()
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = map(
        _query_result,
        [
            [
                _make_root_run(root_id_a, example_id),
                _make_root_run(root_id_b, example_id),
            ],
            [
                _make_tool_run(root_id_a, "rep A response"),
                _make_tool_run(root_id_b, "rep B response"),
            ],
        ],
    )
    result = _collect_experiment_traces(client, "exp-name").runs_by_id
    assert len(result) == 2
    assert result[str(root_id_a)]["example_id"] == str(example_id)
    assert result[str(root_id_b)]["example_id"] == str(example_id)


def test_collect_tool_responses_skips_unmatched_trace_id():
    """Tool runs whose trace_id has no matching root run are ignored."""
    root_id = uuid4()
    example_id = uuid4()
    orphan_id = uuid4()
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = map(
        _query_result,
        [
            [_make_root_run(root_id, example_id)],
            [
                _make_tool_run(root_id, "matched response"),
                _make_tool_run(orphan_id, "unmatched response"),
            ],
        ],
    )
    result = _collect_experiment_traces(client, "exp-name").runs_by_id
    assert len(result) == 1
    assert result[str(root_id)]["responses"] == ["matched response"]


def test_collect_tool_responses_skips_empty_output():
    """Tool runs with empty or missing output text are skipped."""
    root_id = uuid4()
    example_id = uuid4()
    empty_run = _make_tool_run(root_id, "")
    empty_run.outputs = {}
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = map(
        _query_result,
        [
            [_make_root_run(root_id, example_id)],
            [empty_run],
        ],
    )
    result = _collect_experiment_traces(client, "exp-name").runs_by_id
    assert result == {}


def test_collect_tool_responses_accepts_content_key():
    """Output stored under 'content' key (fallback) is also captured."""
    root_id = uuid4()
    example_id = uuid4()
    run = _make_tool_run(root_id, "")
    run.outputs = {"content": "ORS 90.325 content"}
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = map(
        _query_result,
        [
            [_make_root_run(root_id, example_id)],
            [run],
        ],
    )
    result = _collect_experiment_traces(client, "exp-name").runs_by_id
    assert result[str(root_id)]["responses"] == ["ORS 90.325 content"]


def test_collect_experiment_traces_collects_unique_sorted_queries():
    """Tool-call query inputs are collected, deduplicated, and sorted."""
    root_id = uuid4()
    example_id = uuid4()
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = map(
        _query_result,
        [
            [_make_root_run(root_id, example_id)],
            [
                _make_tool_run(root_id, "r1", query="beta query"),
                _make_tool_run(root_id, "r2", query="alpha query"),
                _make_tool_run(root_id, "r3", query="beta query"),
            ],
        ],
    )
    assert _collect_experiment_traces(client, "exp-name").queries == [
        "alpha query",
        "beta query",
    ]


# ── _check_retrieval_from_traces ───────────────────────────────────────────────


def _make_stopgap(label: str, targets: list[str]) -> dict:
    return {"label": label, "targets": targets}


def _make_run_entry(example_id: str, responses: list[str]) -> dict:
    return {"example_id": example_id, "responses": responses}


def test_check_retrieval_retirement_candidate(caplog):
    """Every relevant repetition contains the target text → retirement candidate."""
    import logging

    eid = str(uuid4())
    stopgaps = [
        _make_stopgap(
            "ORS 90.425 personal property", ["landlord must give a written notice"]
        )
    ]
    runs_by_id = {
        str(uuid4()): _make_run_entry(
            eid, ["...landlord must give a written notice to the tenant..."]
        )
    }
    facts_by_example = {eid: ["Question pertains to ORS 90.425"]}
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
        )
    assert any("retirement candidate" in r.message for r in caplog.records)


def test_check_retrieval_never_retrieved(caplog):
    """No relevant repetition contains the target text → never retrieved."""
    import logging

    eid = str(uuid4())
    stopgaps = [
        _make_stopgap(
            "ORS 90.425 personal property", ["landlord must give a written notice"]
        )
    ]
    runs_by_id = {
        str(uuid4()): _make_run_entry(
            eid, ["completely unrelated retrieved text about rent"]
        )
    }
    facts_by_example = {eid: ["Question pertains to ORS 90.425"]}
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
        )
    assert any("never retrieved" in r.message for r in caplog.records)


def test_check_retrieval_partially_retrieved(caplog):
    """Some but not all repetitions of a relevant scenario hit → partially retrieved."""
    import logging

    eid = str(uuid4())
    stopgaps = [
        _make_stopgap(
            "ORS 90.425 personal property", ["landlord must give a written notice"]
        )
    ]
    # Two repetitions of the same scenario; one retrieves the target, one does not.
    runs_by_id = {
        str(uuid4()): _make_run_entry(
            eid, ["...landlord must give a written notice..."]
        ),
        str(uuid4()): _make_run_entry(eid, ["unrelated text about security deposits"]),
    }
    facts_by_example = {eid: ["Question pertains to ORS 90.425"]}
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
        )
    assert any("partially retrieved" in r.message for r in caplog.records)
    assert any("1/2" in r.message for r in caplog.records)


def test_check_retrieval_counts_each_repetition_once(caplog):
    """A repetition with multiple tool calls counts as one hit if any call matches."""
    import logging

    eid = str(uuid4())
    stopgaps = [
        _make_stopgap(
            "ORS 90.425 personal property", ["landlord must give a written notice"]
        )
    ]
    # A single repetition made two RAG calls; the target appears in only one.
    runs_by_id = {
        str(uuid4()): _make_run_entry(
            eid,
            ["miss on this call", "...landlord must give a written notice..."],
        )
    }
    facts_by_example = {eid: ["Question pertains to ORS 90.425"]}
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
        )
    # One repetition, one hit — not 1/2 across the two tool calls.
    assert any("retirement candidate" in r.message for r in caplog.records)
    assert any("1/1" in r.message for r in caplog.records)


def test_check_retrieval_filters_to_relevant_examples(caplog):
    """Repetitions of examples whose facts don't mention the ORS are excluded."""
    import logging

    relevant_eid = str(uuid4())
    irrelevant_eid = str(uuid4())
    stopgaps = [
        _make_stopgap(
            "ORS 90.425 personal property", ["landlord must give a written notice"]
        )
    ]
    runs_by_id = {
        str(uuid4()): _make_run_entry(
            relevant_eid, ["...landlord must give a written notice..."]
        ),
        str(uuid4()): _make_run_entry(irrelevant_eid, ["unrelated text"]),
    }
    facts_by_example = {
        relevant_eid: ["Question pertains to ORS 90.425"],
        irrelevant_eid: ["Question pertains to ORS 90.394"],
    }
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
        )
    # The irrelevant repetition missed, but it's excluded — only the relevant one counts.
    assert any("retirement candidate" in r.message for r in caplog.records)
    assert any("1/1" in r.message for r in caplog.records)


def test_check_retrieval_no_relevant_scenarios(caplog):
    """No examples whose facts mention the ORS → logs 'no relevant scenarios'."""
    import logging

    eid = str(uuid4())
    stopgaps = [
        _make_stopgap(
            "ORS 90.425 personal property", ["landlord must give a written notice"]
        )
    ]
    runs_by_id = {str(uuid4()): _make_run_entry(eid, ["some retrieved text"])}
    facts_by_example = {eid: ["Question pertains to ORS 90.394"]}
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
        )
    assert any("no relevant scenarios" in r.message for r in caplog.records)


def test_check_retrieval_normalizes_whitespace(caplog):
    """Target phrase with internal newlines in corpus text still matches."""
    import logging

    eid = str(uuid4())
    stopgaps = [
        _make_stopgap(
            "ORS 90.425 personal property", ["landlord must give a written notice"]
        )
    ]
    # Corpus text has a line break in the middle of the target phrase.
    runs_by_id = {
        str(uuid4()): _make_run_entry(
            eid, ["...landlord must give a written\nnotice to the tenant..."]
        )
    }
    facts_by_example = {eid: ["Question pertains to ORS 90.425"]}
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
        )
    assert any("retirement candidate" in r.message for r in caplog.records)


def test_check_retrieval_empty_runs_does_not_raise(caplog):
    """Empty runs_by_id is handled gracefully without raising."""
    import logging

    stopgaps = [_make_stopgap("ORS 90.425 personal property", ["some target"])]
    with caplog.at_level(logging.INFO):
        _check_retrieval_from_traces(
            stopgaps, {}, {}, logging.getLogger("test_retrieval")
        )
    # No relevant repetitions exist, so the STOPGAP is reported as having no coverage.
    assert any("no relevant scenarios" in r.message for r in caplog.records)


def test_check_retrieval_returns_coverage_gap():
    """A STOPGAP with no relevant repetitions makes the function report a coverage gap."""
    import logging

    eid = str(uuid4())
    stopgaps = [_make_stopgap("ORS 90.425 personal property", ["some target"])]
    runs_by_id = {str(uuid4()): _make_run_entry(eid, ["unrelated"])}
    facts_by_example = {eid: ["Question pertains to ORS 90.394"]}
    gap = _check_retrieval_from_traces(
        stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
    )
    assert gap is True


def test_check_retrieval_no_coverage_gap_when_all_covered():
    """When every STOPGAP has relevant repetitions, no coverage gap is reported."""
    import logging

    eid = str(uuid4())
    stopgaps = [_make_stopgap("ORS 90.425 personal property", ["landlord must give"])]
    runs_by_id = {str(uuid4()): _make_run_entry(eid, ["landlord must give notice"])}
    facts_by_example = {eid: ["Question pertains to ORS 90.425"]}
    gap = _check_retrieval_from_traces(
        stopgaps, runs_by_id, facts_by_example, logging.getLogger("test_retrieval")
    )
    assert gap is False


# ── datastore short-circuit ───────────────────────────────────────────────────


def test_as_utc_naive_assumed_utc():
    """A naive datetime is treated as UTC."""
    from datetime import datetime, timezone

    dt = datetime(2026, 6, 1, 12, 0, 0)
    assert _as_utc(dt) == datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_as_utc_aware_converted():
    """An aware datetime is converted to UTC."""
    from datetime import datetime, timedelta, timezone

    dt = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone(timedelta(hours=-7)))
    assert _as_utc(dt) == datetime(2026, 6, 1, 19, 0, 0, tzinfo=timezone.utc)


def test_collect_experiment_traces_latest_run_time_returns_max():
    """latest_run_time is the max start_time across an experiment's root runs."""
    from datetime import datetime

    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    r1 = MagicMock(start_time=datetime(2026, 6, 1, 10, 0, 0), reference_example_id=None)
    r2 = MagicMock(start_time=datetime(2026, 6, 1, 11, 0, 0), reference_example_id=None)
    client.runs.query.side_effect = [
        _query_result([r1, r2]),
        _query_result([]),
    ]  # root-run pass, then tool-run pass
    traces = _collect_experiment_traces(client, "exp")
    assert traces.latest_run_time == datetime(2026, 6, 1, 11, 0, 0)


def test_collect_experiment_traces_latest_run_time_none_when_no_runs():
    """latest_run_time is None when there are no root runs with start times."""
    client = MagicMock()
    client.read_project.return_value = MagicMock(id=uuid4())
    client.runs.query.side_effect = [
        _query_result([]),
        _query_result([]),
    ]  # root-run pass, then tool-run pass
    assert _collect_experiment_traces(client, "exp").latest_run_time is None


def test_datastore_unchanged_true_when_ds_older_than_experiment():
    """Datastore last-update before the experiment ran → unchanged → True."""
    import logging
    from datetime import datetime

    with patch(
        "evaluate.langsmith_dataset._datastore_last_update_time",
        return_value=datetime(2026, 6, 1, 12, 0, 0),
    ):
        assert (
            _datastore_unchanged_since_experiment(
                datetime(2026, 6, 10, 12, 0, 0), logging.getLogger("t")
            )
            is True
        )


def test_datastore_unchanged_false_when_reindexed_after_experiment():
    """Datastore reindexed after the experiment ran → changed → False."""
    import logging
    from datetime import datetime

    with patch(
        "evaluate.langsmith_dataset._datastore_last_update_time",
        return_value=datetime(2026, 6, 10, 12, 0, 0),
    ):
        assert (
            _datastore_unchanged_since_experiment(
                datetime(2026, 6, 1, 12, 0, 0), logging.getLogger("t")
            )
            is False
        )


def test_datastore_unchanged_false_when_timing_unavailable():
    """Falls open (False) when either timestamp can't be determined."""
    import logging

    with patch(
        "evaluate.langsmith_dataset._datastore_last_update_time",
        return_value=None,
    ):
        assert (
            _datastore_unchanged_since_experiment(None, logging.getLogger("t")) is False
        )


# ── _message_text ──────────────────────────────────────────────────────────────


def test_message_text_plain_string():
    assert _message_text("hello") == "hello"


def test_message_text_joins_text_blocks():
    content = [{"type": "text", "text": "one"}, {"type": "text", "text": "two"}]
    assert _message_text(content) == "one\ntwo"


def test_message_text_drops_non_text_blocks():
    # Reasoning signatures and other structured payloads carry no "text" type.
    content = [
        {"type": "reasoning", "signature": "abc"},
        {"type": "text", "text": "kept"},
    ]
    assert _message_text(content) == "kept"


def test_message_text_non_string_non_list_returns_empty():
    assert _message_text(None) == ""
    assert _message_text({"type": "text", "text": "x"}) == ""


# ── _render_transcript ─────────────────────────────────────────────────────────


def test_render_transcript_bolds_roles():
    messages = [
        {"role": "human", "content": "hi"},
        {"role": "ai", "content": "hello"},
    ]
    out = _render_transcript(messages)
    assert "> **User:** hi" in out
    assert "> **Assistant:** hello" in out


def test_render_transcript_drops_tool_and_system_messages():
    messages = [
        {"role": "human", "content": "q"},
        {"role": "tool", "content": "RAG retrieval dump"},
        {"role": "system", "content": "you are a bot"},
        {"role": "ai", "content": "a"},
    ]
    out = _render_transcript(messages)
    assert "RAG retrieval dump" not in out
    assert "you are a bot" not in out
    assert "**User:** q" in out
    assert "**Assistant:** a" in out


def test_render_transcript_reads_type_key():
    # LangChain-serialised messages use "type" rather than "role".
    messages = [{"type": "human", "content": "hi"}]
    assert "> **User:** hi" in _render_transcript(messages)


def test_render_transcript_skips_empty_content():
    messages = [
        {"role": "human", "content": ""},
        {"role": "ai", "content": "only this"},
    ]
    out = _render_transcript(messages)
    assert "only this" in out
    assert "**User:**" not in out


def test_render_transcript_quotes_every_line():
    messages = [{"role": "ai", "content": "line1\nline2"}]
    out = _render_transcript(messages)
    assert "> **Assistant:** line1" in out
    assert "> line2" in out


def test_render_transcript_empty_messages():
    assert _render_transcript([]) == ""
    assert _render_transcript(None) == ""


# ── cmd_experiment_markdown ────────────────────────────────────────────────────


# A fixed run id with hex letters in every group. The markdown export is PII-scanned
# and a random uuid4 occasionally reads as a card number (long digit runs joined by
# hyphens), which made the "no PII warning" test flaky.
_MD_RUN_ID = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")


def _make_md_run(messages, city=None, state="or", start_time=None):
    r = MagicMock()
    r.id = _MD_RUN_ID
    r.inputs = {"city": city, "state": state, "messages": messages}
    r.start_time = start_time or datetime(2026, 6, 20, tzinfo=timezone.utc)
    return r


def _md_args(file, *, days=RETENTION_DAYS, force=False, dry_run=False):
    return MagicMock(
        experiment="tenantfirstaid-prod",
        file=file,
        days=days,
        force=force,
        dry_run=dry_run,
    )


def _md_client(runs):
    client = MagicMock()
    client.read_project.return_value = _make_project("tenantfirstaid-prod", "proj-1")
    client.runs.query.return_value = _query_result(runs)
    return client


def test_cmd_experiment_markdown_writes_transcript(tmp_path):
    out = tmp_path / "traces.md"
    runs = [
        _make_md_run(
            [{"role": "human", "content": "Can I be evicted?"}],
            city="portland",
            state="or",
        )
    ]
    with patch("evaluate.langsmith_dataset.make_client", return_value=_md_client(runs)):
        cmd_experiment_markdown(_md_args(out))

    text = out.read_text()
    assert "# Traces from `tenantfirstaid-prod`" in text
    assert "## Example 1" in text
    assert "- **city:** `portland`" in text
    assert "- **state:** `or`" in text
    assert "> **User:** Can I be evicted?" in text


def test_cmd_experiment_markdown_drops_tool_messages(tmp_path):
    out = tmp_path / "traces.md"
    runs = [
        _make_md_run(
            [
                {"role": "human", "content": "q"},
                {"role": "tool", "content": "internal RAG payload"},
                {"role": "ai", "content": "a"},
            ]
        )
    ]
    with patch("evaluate.langsmith_dataset.make_client", return_value=_md_client(runs)):
        cmd_experiment_markdown(_md_args(out))

    assert "internal RAG payload" not in out.read_text()


def test_cmd_experiment_markdown_dry_run_does_not_write(tmp_path, capsys):
    out = tmp_path / "traces.md"
    runs = [_make_md_run([{"role": "human", "content": "q"}])]
    with patch("evaluate.langsmith_dataset.make_client", return_value=_md_client(runs)):
        cmd_experiment_markdown(_md_args(out, dry_run=True))

    assert not out.exists()
    assert "Would write 1 examples" in capsys.readouterr().out


def test_cmd_experiment_markdown_respects_days(tmp_path):
    out = tmp_path / "traces.md"
    client = _md_client([_make_md_run([{"role": "human", "content": "q"}])])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_markdown(_md_args(out, days=3))

    start_time = client.runs.query.call_args.kwargs["min_start_time"]
    expected = datetime.now(timezone.utc) - timedelta(days=3)
    assert abs((expected - start_time).total_seconds()) < 60
    assert "Window: last 3 days" in out.read_text()


def test_cmd_experiment_markdown_clamps_and_warns(tmp_path, capsys):
    out = tmp_path / "traces.md"
    client = _md_client([_make_md_run([{"role": "human", "content": "q"}])])
    with patch("evaluate.langsmith_dataset.make_client", return_value=client):
        cmd_experiment_markdown(_md_args(out, days=30))

    err = capsys.readouterr().err
    assert "exceeds" in err
    assert f"clamping to {RETENTION_DAYS}" in err

    start_time = client.runs.query.call_args.kwargs["min_start_time"]
    expected = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    assert abs((expected - start_time).total_seconds()) < 60
    assert f"Window: last {RETENTION_DAYS} days" in out.read_text()


def test_cmd_experiment_markdown_aborts_on_dirty_file(tmp_path, capsys):
    out = tmp_path / "traces.md"
    out.write_text("existing")
    with patch("evaluate.langsmith_dataset._git_is_clean", return_value=False):
        with pytest.raises(SystemExit):
            cmd_experiment_markdown(_md_args(out))

    assert "uncommitted changes" in capsys.readouterr().err
    assert out.read_text() == "existing"


def test_cmd_experiment_markdown_force_overwrites_dirty_file(tmp_path):
    out = tmp_path / "traces.md"
    out.write_text("existing")
    runs = [_make_md_run([{"role": "human", "content": "fresh"}])]
    with (
        patch("evaluate.langsmith_dataset._git_is_clean", return_value=False),
        patch("evaluate.langsmith_dataset.make_client", return_value=_md_client(runs)),
    ):
        cmd_experiment_markdown(_md_args(out, force=True))

    assert "fresh" in out.read_text()


# ── _scan_pii / _warn_pii ──────────────────────────────────────────────────────


def test_scan_pii_detects_common_categories():
    text = (
        "Reach me at jane.doe@example.com or 503-555-0142. "
        "SSN 123-45-6789, I live at 4220 SE Belmont Street."
    )
    findings = _scan_pii(text)
    assert findings["email"] == ["jane.doe@example.com"]
    assert findings["ssn"] == ["123-45-6789"]
    assert "phone" in findings
    assert "street_address" in findings


def test_scan_pii_clean_text_returns_empty():
    assert _scan_pii("Under ORS 90.427 a landlord must give notice.") == {}


def test_scan_pii_dedupes_matches():
    text = "a@b.com then again a@b.com"
    assert _scan_pii(text)["email"] == ["a@b.com"]


def test_scan_pii_picks_up_new_registry_entries():
    # New checks are added by extending the registry; _scan_pii should use them.
    import re as _re

    from evaluate import langsmith_dataset as mod

    with patch.dict(
        mod._PII_PATTERNS, {"zip5": _re.compile(r"\b\d{5}\b")}, clear=False
    ):
        assert _scan_pii("Portland 97214")["zip5"] == ["97214"]


def test_warn_pii_silent_when_no_findings(capsys):
    _warn_pii({}, Path("out.md"))
    assert capsys.readouterr().err == ""


def test_warn_pii_summarizes_findings(capsys):
    _warn_pii({"email": ["a@b.com", "c@d.com"]}, Path("out.md"))
    err = capsys.readouterr().err
    assert "out.md may contain PII" in err
    assert "email: 2 unique" in err


def test_warn_pii_truncates_long_match_lists(capsys):
    emails = [f"user{i}@example.com" for i in range(8)]
    _warn_pii({"email": emails}, Path("out.md"))
    err = capsys.readouterr().err
    assert "(+3 more)" in err


def test_cmd_experiment_markdown_warns_on_pii(tmp_path, capsys):
    out = tmp_path / "traces.md"
    runs = [
        _make_md_run([{"role": "human", "content": "Email me at tenant@example.com"}])
    ]
    with patch("evaluate.langsmith_dataset.make_client", return_value=_md_client(runs)):
        cmd_experiment_markdown(_md_args(out))

    err = capsys.readouterr().err
    assert "may contain PII" in err
    assert "tenant@example.com" in err
    # Warn-only: the file is still written.
    assert out.exists()


def test_cmd_experiment_markdown_no_pii_warning_when_clean(tmp_path, capsys):
    out = tmp_path / "traces.md"
    runs = [_make_md_run([{"role": "human", "content": "Can I be evicted?"}])]
    with patch("evaluate.langsmith_dataset.make_client", return_value=_md_client(runs)):
        cmd_experiment_markdown(_md_args(out))

    assert "may contain PII" not in capsys.readouterr().err


def test_scenario_id_parse_accepts_int_enum_member():
    """An IntEnum member parses to a ScenarioId rather than raising, honoring parse's contract that it never raises for an unusable value."""

    class _Scenario(enum.IntEnum):
        EVICTION = 7

    parsed = ScenarioId.parse(_Scenario.EVICTION)
    assert parsed == 7
    assert type(parsed) is ScenarioId


def test_adopt_warnings_validates_supplied_metadata():
    """_adopt_warnings validates the caller-supplied metadata object, not the fallback.

    The previous version asserted only isinstance(..., list), which an empty list
    satisfies - so it passed whether or not the schema check ran at all.
    """
    example = {"inputs": {"query": "Can my landlord raise rent mid-lease?"}}

    # {"scenario_id": 42} is missing city, state, tags and dataset_split, all of
    # which langsmith_example_schema.json marks required, so the schema pass must
    # produce warnings naming them.
    supplied = _adopt_warnings(example, None, {"scenario_id": 42})
    assert any("schema-invalid" in w for w in supplied)
    for missing in ("city", "state", "tags", "dataset_split"):
        assert any(missing in w for w in supplied), missing

    # Omitting the argument falls back to _adopt_metadata(example, scenario_id=0),
    # which builds a different metadata object - so the two calls must not produce
    # the same warnings. That difference is what proves the supplied object is the
    # one being validated.
    fallback = _adopt_warnings(example)
    assert supplied != fallback


def test_scenario_id_is_unlabeled():
    """is_unlabeled reports whether an example carries an integer scenario_id without callers decoding sort_key's private tuple encoding."""

    class _Example:
        def __init__(self, metadata):
            self.metadata = metadata

    assert ScenarioId.is_unlabeled(_Example({})) is True
    assert ScenarioId.is_unlabeled(_Example(None)) is True
    assert ScenarioId.is_unlabeled(_Example({"scenario_id": 3})) is False


def test_query_text_coerces_non_string_and_missing_values():
    """_query_text stringifies a non-string inputs.query and returns the empty string for a falsy or absent one, so callers can test emptiness without handling None."""
    assert _query_text({"inputs": {"query": "  spaced  "}}) == "spaced"
    assert _query_text({"inputs": {"query": 42}}) == "42"
    assert _query_text({"inputs": {"query": None}}) == ""
    assert _query_text({}) == ""


def test_cmd_dataset_validate_rejects_duplicate_scenario_ids(tmp_path, capsys):
    """Two records sharing a scenario_id fail validation, naming both line numbers."""
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    f.write_text(
        "\n".join(
            json.dumps(r)
            for r in (
                _make_valid_record(scenario_id=1),
                _make_valid_record(scenario_id=2),
                _make_valid_record(scenario_id=1),
            )
        )
        + "\n"
    )

    args = MagicMock()
    args.file = f
    args.schema = DEFAULT_SCHEMA

    with pytest.raises(SystemExit) as exc:
        cmd_dataset_validate(args)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "duplicate scenario_id 1" in err
    assert "Line 3" in err
    assert "line 1" in err


def test_cmd_dataset_validate_accepts_distinct_scenario_ids(tmp_path, capsys):
    """The duplicate check must not fire on the happy path."""
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    f = tmp_path / "data.jsonl"
    f.write_text(
        "\n".join(
            json.dumps(r)
            for r in (
                _make_valid_record(scenario_id=1),
                _make_valid_record(scenario_id=2),
            )
        )
        + "\n"
    )

    args = MagicMock()
    args.file = f
    args.schema = DEFAULT_SCHEMA

    cmd_dataset_validate(args)
    assert "valid" in capsys.readouterr().out


def test_cmd_dataset_validate_ignores_records_without_a_scenario_id(tmp_path, capsys):
    """Two records that both lack a parseable scenario_id are not duplicates of each other."""
    from evaluate.langsmith_dataset import DEFAULT_SCHEMA

    unlabeled = _make_valid_record(scenario_id=1)
    del unlabeled["metadata"]["scenario_id"]

    f = tmp_path / "data.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in (unlabeled, dict(unlabeled))) + "\n")

    args = MagicMock()
    args.file = f
    args.schema = DEFAULT_SCHEMA

    try:
        cmd_dataset_validate(args)
    except SystemExit:
        # The records may fail the JSON schema's required-property check; what must NOT
        # happen is a duplicate-scenario_id report.
        pass
    assert "duplicate scenario_id" not in capsys.readouterr().err
