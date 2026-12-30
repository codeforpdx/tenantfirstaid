"""Tests for the law index check that runs before an evaluation."""

import base64
import hashlib
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.api_core.exceptions import NotFound
from google.cloud import discoveryengine_v1 as discoveryengine
from hypothesis import given
from hypothesis import strategies as st

from evaluate import law_index_preflight as preflight
from evaluate import run_langsmith_evaluation as runner
from evaluate.law_index_preflight import (
    LawFile,
    LawIndexMismatch,
    LawIndexUnreadableError,
    compare_law_files,
    describe_law_mismatch,
    read_indexed_law_files,
    read_repo_law_files,
)
from tenantfirstaid.datastores import CorpusConfig

INDEXED_AT = datetime(2026, 5, 9, tzinfo=UTC)


def _md5(text: str) -> str:
    return base64.b64encode(hashlib.md5(text.encode()).digest()).decode()


def _files(**contents: str) -> dict[str, frozenset[LawFile]]:
    return {
        name: frozenset({LawFile(md5=_md5(text), city="null")})
        for name, text in contents.items()
    }


# ── compare_law_files ─────────────────────────────────────────────────────────


def test_compare_sorts_each_kind_of_difference():
    mismatch = compare_law_files(
        repo=_files(same="1", edited="1", new="1"),
        index=_files(same="1", edited="2", removed="1"),
    )
    assert mismatch == LawIndexMismatch(
        changed=("edited",), only_in_repo=("new",), only_in_index=("removed",)
    )
    assert mismatch.summary() == (
        "changed: edited; only in repo: new; only in index: removed"
    )


def test_compare_notices_a_different_city():
    text = _md5("1")
    mismatch = compare_law_files(
        repo={"a.txt": frozenset({LawFile(text, "portland")})},
        index={"a.txt": frozenset({LawFile(text, "null")})},
    )
    assert mismatch == LawIndexMismatch(changed=("a.txt",))


def test_compare_notices_an_old_copy_next_to_the_current_one():
    current, old = LawFile(_md5("new"), "null"), LawFile(_md5("old"), "null")
    mismatch = compare_law_files(
        repo={"a.txt": frozenset({current})},
        index={"a.txt": frozenset({current, old})},
    )
    assert mismatch == LawIndexMismatch(changed=("a.txt",))


_LAW_FILES = st.dictionaries(
    st.sampled_from("abcd"),
    st.frozensets(
        st.builds(LawFile, md5=st.sampled_from("xy"), city=st.sampled_from("pq")),
        min_size=1,
    ),
)


@given(repo=_LAW_FILES, index=_LAW_FILES)
def test_compare_reports_exactly_the_files_that_differ(
    repo: dict[str, frozenset[LawFile]], index: dict[str, frozenset[LawFile]]
):
    mismatch = compare_law_files(repo=repo, index=index) or LawIndexMismatch()
    reported = [*mismatch.changed, *mismatch.only_in_repo, *mismatch.only_in_index]
    assert sorted(reported) == sorted(
        name for name in repo.keys() | index.keys() if repo.get(name) != index.get(name)
    )


# ── Reading both sides ────────────────────────────────────────────────────────


def test_repo_files_carry_their_checksum_and_city(tmp_path: Path):
    (tmp_path / "2025").mkdir()
    (tmp_path / "2025" / "state.txt").write_text("state law")
    (tmp_path / "portland").mkdir()
    (tmp_path / "portland" / "city.txt").write_text("city law")
    (tmp_path / "metadata.jsonl").write_text("{}")
    assert read_repo_law_files(tmp_path) == {
        "state.txt": {LawFile(_md5("state law"), "null")},
        "city.txt": {LawFile(_md5("city law"), "portland")},
    }


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace both Google clients with an index of one Portland file."""
    blob = SimpleNamespace(
        md5_hash=_md5("city law"), updated=INDEXED_AT - timedelta(hours=1)
    )
    documents = MagicMock()
    documents.return_value.list_documents.return_value = [
        discoveryengine.Document(
            struct_data={"city": "portland", "state": "or"},
            content={"uri": "gs://laws/2025/city.txt"},
            index_time=INDEXED_AT,
        )
    ]
    storage = MagicMock()
    storage.return_value.bucket.return_value.get_blob.return_value = blob
    monkeypatch.setattr(preflight.discoveryengine, "DocumentServiceClient", documents)
    monkeypatch.setattr(preflight.storage, "Client", storage)
    return SimpleNamespace(blob=blob, documents=documents, storage=storage)


def _corpus() -> CorpusConfig:
    gcp = MagicMock(project="our-project", location="global")
    return CorpusConfig(gcp=gcp, datastores={"laws": "our-index"})


def test_indexed_files_are_read_from_the_configured_index(google: SimpleNamespace):
    assert read_indexed_law_files(_corpus()) == {
        "city.txt": {LawFile(_md5("city law"), "portland")}
    }
    parent = google.documents.return_value.list_documents.call_args.kwargs["parent"]
    assert parent == (
        "projects/our-project/locations/global/collections/default_collection"
        "/dataStores/our-index/branches/default_branch"
    )
    google.storage.return_value.bucket.assert_called_with("laws")
    google.storage.return_value.bucket.return_value.get_blob.assert_called_with(
        "2025/city.txt"
    )


def test_a_file_replaced_after_indexing_has_no_known_content(google: SimpleNamespace):
    google.blob.updated = INDEXED_AT + timedelta(seconds=1)
    assert read_indexed_law_files(_corpus()) == {
        "city.txt": {LawFile(None, "portland")}
    }


def test_a_file_deleted_after_indexing_has_no_known_content(google: SimpleNamespace):
    google.storage.return_value.bucket.return_value.get_blob.return_value = None
    assert read_indexed_law_files(_corpus()) == {
        "city.txt": {LawFile(None, "portland")}
    }


def test_a_google_error_is_reported_as_unreadable(google: SimpleNamespace):
    google.documents.return_value.list_documents.side_effect = NotFound("no such index")
    with pytest.raises(LawIndexUnreadableError, match="no such index"):
        read_indexed_law_files(_corpus())


def test_description_names_the_index_the_setting_and_the_override():
    text = describe_law_mismatch(LawIndexMismatch(changed=("ORS090.txt",)), "old-index")
    assert "'old-index'" in text
    assert "changed: ORS090.txt" in text
    assert "VERTEX_AI_DATASTORE_LAWS in backend/.env" in text
    assert "/issues/276" in text
    assert "--allow-law-index-mismatch" in text


# ── The check inside a run ────────────────────────────────────────────────────


def _use_index(monkeypatch: pytest.MonkeyPatch, read: MagicMock) -> None:
    monkeypatch.setattr(preflight.CorpusConfig, "from_env", lambda: _corpus())
    monkeypatch.setattr(preflight, "read_indexed_law_files", read)


@pytest.mark.parametrize("allow", [True, False])
def test_check_records_that_the_index_matches(
    monkeypatch: pytest.MonkeyPatch, allow: bool
):
    _use_index(monkeypatch, MagicMock(return_value=read_repo_law_files()))
    assert preflight.check_law_index(allow_mismatch=allow) == "yes"


def _index_without_ors090() -> MagicMock:
    files = {k: v for k, v in read_repo_law_files().items() if k != "ORS090.txt"}
    return MagicMock(return_value=files)


def _unreadable_index() -> MagicMock:
    return MagicMock(side_effect=LawIndexUnreadableError("permission denied"))


@pytest.mark.parametrize(
    "read, message, recorded",
    [
        (_index_without_ors090(), "ORS090.txt", "no (only in repo: ORS090.txt)"),
        (
            _unreadable_index(),
            "permission denied",
            "not checked (could not read the index)",
        ),
    ],
    ids=["differs", "unreadable"],
)
def test_check_stops_unless_overridden(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    read: MagicMock,
    message: str,
    recorded: str,
):
    _use_index(monkeypatch, read)
    with pytest.raises(runner.LawIndexMismatchError, match=message):
        preflight.check_law_index(allow_mismatch=False)
    assert preflight.check_law_index(allow_mismatch=True) == recorded
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("allow", [True, False])
def test_run_checks_the_index_before_generating_answers(
    monkeypatch: pytest.MonkeyPatch, allow: bool
):
    evaluate = MagicMock()
    check = MagicMock(side_effect=runner.LawIndexMismatchError("old law"))
    monkeypatch.setattr(runner, "Client", MagicMock())
    monkeypatch.setattr(runner, "evaluate", evaluate)
    monkeypatch.setattr(runner, "check_law_index", check)
    with pytest.raises(runner.LawIndexMismatchError):
        runner.run_evaluation(
            dataset_name="some-other-dataset", allow_law_index_mismatch=allow
        )
    check.assert_called_once_with(allow_mismatch=allow)
    evaluate.assert_not_called()


@pytest.mark.parametrize(
    "flags, allowed", [([], False), (["--allow-law-index-mismatch"], True)]
)
def test_main_passes_the_flag_and_prints_the_error(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
    allowed: bool,
):
    run = MagicMock(side_effect=runner.LawIndexMismatchError("old law"))
    monkeypatch.setattr(runner, "run_evaluation", run)
    monkeypatch.setattr(sys, "argv", ["run-langsmith-evaluation", *flags])
    with pytest.raises(SystemExit) as stopped:
        runner.main()
    assert stopped.value.code == 1
    assert run.call_args.kwargs["allow_law_index_mismatch"] is allowed
    assert "error: old law" in capsys.readouterr().err
