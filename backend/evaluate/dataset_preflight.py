"""Check that a LangSmith dataset matches the repo copy before an evaluation runs.

The check only reads from LangSmith. The dataset there is shared by the whole
team, so a person decides which copy is right and runs the commands to fix it.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from langsmith import Client

from evaluate.langsmith_dataset import (
    DEFAULT_JSONL,
    ScenarioId,
    _example_content_diff,
    _load_examples,
    _unlabeled_label,
    _Validate,
)


def _join(scenario_ids: Iterable[ScenarioId]) -> str:
    return ", ".join(str(scenario_id) for scenario_id in scenario_ids)


@dataclass(frozen=True)
class DatasetMismatch:
    """How a LangSmith dataset differs from the repo copy."""

    changed: tuple[ScenarioId, ...] = ()
    only_in_repo: tuple[ScenarioId, ...] = ()
    only_in_langsmith: tuple[ScenarioId, ...] = ()
    # These appear more than once in LangSmith, so a run would score them twice.
    repeated: tuple[ScenarioId, ...] = ()
    # These are labels of LangSmith examples that have no scenario_id.
    unlabeled: tuple[str, ...] = ()

    def summary(self) -> str:
        """Return one line that names only the kinds of difference present."""
        kinds = {
            "changed": _join(self.changed),
            "only in repo": _join(self.only_in_repo),
            "only in LangSmith": _join(self.only_in_langsmith),
            "repeated in LangSmith": _join(self.repeated),
            "without scenario_id": str(len(self.unlabeled) or ""),
        }
        return "; ".join(f"{kind}: {value}" for kind, value in kinds.items() if value)


class DatasetMismatchError(Exception):
    """Raised when a LangSmith dataset differs from the repo copy."""


def compare_examples(
    *, repo: list[dict], langsmith: list[dict]
) -> DatasetMismatch | None:
    """Return how the two copies differ, or None when they match."""
    repo_by_id, _ = ScenarioId.partition(repo)
    langsmith_by_id, unlabeled = ScenarioId.partition(langsmith)
    # The partition above keeps only one example per scenario_id, so repeats
    # have to be counted separately.
    counts = Counter(
        scenario_id
        for example in langsmith
        if (scenario_id := ScenarioId.from_metadata(example.get("metadata")))
        is not None
    )
    mismatch = DatasetMismatch(
        changed=tuple(
            sorted(
                scenario_id
                for scenario_id in repo_by_id.keys() & langsmith_by_id.keys()
                if _example_content_diff(
                    repo_by_id[scenario_id], langsmith_by_id[scenario_id]
                )
            )
        ),
        only_in_repo=tuple(sorted(repo_by_id.keys() - langsmith_by_id.keys())),
        only_in_langsmith=tuple(sorted(langsmith_by_id.keys() - repo_by_id.keys())),
        repeated=tuple(sorted(sid for sid, count in counts.items() if count > 1)),
        unlabeled=tuple(_unlabeled_label(example) for example in unlabeled),
    )
    return None if mismatch == DatasetMismatch() else mismatch


def find_mismatch(client: Client, dataset_name: str) -> DatasetMismatch | None:
    """Return how the named LangSmith dataset differs from DEFAULT_JSONL."""
    return compare_examples(
        repo=_load_examples(DEFAULT_JSONL, client, validate=_Validate("error")),
        langsmith=_load_examples(dataset_name, client),
    )


def describe_mismatch(mismatch: DatasetMismatch, dataset_name: str) -> str:
    """Return a message that lists the differences and the commands to fix them."""
    cli = "  uv run langsmith-dataset"
    lines = [
        f"The LangSmith dataset '{dataset_name}' differs from {DEFAULT_JSONL.name}:",
        f"  {mismatch.summary()}",
        "",
        "To see the differences (< is the repo, > is LangSmith):",
        f"{cli} dataset diff {DEFAULT_JSONL} {dataset_name}",
    ]
    if mismatch.changed:
        lines += [
            "",
            "To replace the changed scenarios in LangSmith with the repo's version:",
            *(
                f"{cli} example update {dataset_name} {scenario_id}"
                for scenario_id in mismatch.changed
            ),
        ]
    if mismatch.only_in_repo:
        lines += [
            "",
            "To add the scenarios that LangSmith does not have:",
            f"{cli} dataset push {DEFAULT_JSONL} {dataset_name}",
        ]
    if mismatch.repeated:
        lines += [
            "",
            "Delete the extra copies of the repeated scenarios in the LangSmith UI.",
        ]
    if mismatch.unlabeled:
        lines += [
            "",
            "To give these LangSmith examples a scenario_id:",
            *(f"  {label}" for label in mismatch.unlabeled),
            f"{cli} example adopt {dataset_name}",
        ]
    if mismatch.changed or mismatch.only_in_langsmith or mismatch.unlabeled:
        lines += [
            "",
            "If LangSmith has the right version instead, replace the whole repo file:",
            f"{cli} dataset pull {dataset_name}",
        ]
    lines += ["", "To run anyway, pass --allow-dataset-mismatch."]
    return "\n".join(lines)
