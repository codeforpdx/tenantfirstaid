"""CLI for manipulating LangSmith datasets, examples, experiments, runs, and evaluators.

Remote references are bare dataset/experiment names as they appear in LangSmith.
Local references are file paths ending in .jsonl.

Usage examples:
    dataset list
    dataset push ./my-dataset.jsonl my-dataset
    dataset pull my-dataset ./my-dataset.jsonl
    dataset diff ./my-dataset.jsonl my-dataset
    dataset validate ./my-dataset.jsonl
    example list my-dataset
    example adopt my-dataset --dry-run
    experiment list my-dataset
    experiment show <name-or-uuid>
    experiment stats <name-or-uuid>
    experiment markdown <name-or-uuid> ./traces.md
    runs exemplars <name-or-uuid> <scenario-id> --evaluator "legal correctness"
    runs show --project <name-or-uuid> <run-id> [<run-id> ...]
    runs trace --project <name-or-uuid> <run-id>
    runs trace --project <name-or-uuid> <run-id> --verbose
    prompt list
    prompt pull tfa-legal-correctness evaluators/legal_correctness.md
    prompt pull tfa-tone evaluators/tone.md --dry-run
"""

import argparse
import asyncio
import difflib
import functools
import json
import logging
import math
import re
import statistics
import subprocess
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypeVar, cast

lazy import jsonschema
lazy from langchain_core.prompts import (
    ChatPromptTemplate,
    PromptTemplate,
    SystemMessagePromptTemplate,
)
lazy from langchain_core.runnables import RunnableSequence
lazy from langsmith import Client
lazy from langsmith import utils as langsmith_utils
lazy from langsmith.schemas import TracerSessionResult
lazy from langsmith.types import Run, RunSelectField, TraceListRunsResponse

lazy from evaluate import tracing
lazy from evaluate.eval_history import (
    HISTORY_DIR,  # used in cmd_history_baseline for the full entry listing
    append_section,
    find_baseline,
    find_entry,
    parse_frontmatter,
)
lazy from evaluate.langsmith_runs import RETENTION_DAYS, query_runs, read_project
lazy from evaluate.results_display import ScenarioResult, print_consistency_stats

EVALUATE_DIR = Path(__file__).parent
DEFAULT_SCHEMA = EVALUATE_DIR / "langsmith_example_schema.json"
DEFAULT_DATASET_NAME = "tenant-legal-qa-scenarios"
DEFAULT_JSONL = EVALUATE_DIR / "dataset-tenant-legal-qa-examples.jsonl"
_SYSTEM_PROMPT_PATH = EVALUATE_DIR.parent / "tenantfirstaid" / "system_prompt.md"

# Sort fallback for examples the API returns without a creation timestamp.
_EPOCH = datetime.min.replace(tzinfo=timezone.utc)


@dataclass(frozen=True)
class _Validate:
    """Validation configuration for _read_jsonl.

    mode="error"  raises ValueError listing all violations with line numbers.
    mode="warn"   prints the same information to stderr and continues.
    """

    mode: Literal["error", "warn"]
    schema: Path = field(default_factory=lambda: DEFAULT_SCHEMA)


def _tabulate(
    rows: Sequence[Sequence[str]], headers: Sequence[str] | None = None
) -> None:
    """Print rows in aligned columns, optionally with a header row and separator."""
    all_rows: list[Sequence[str]] = list(([headers] if headers else []) + list(rows))
    if not all_rows:
        return
    ncols = len(all_rows[0])
    widths = [max(len(r[i]) for r in all_rows) for i in range(ncols)]

    def fmt(row: Sequence[str]) -> str:
        return "  " + "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row))

    if headers:
        print(fmt(headers))
        print("  " + "  ".join("-" * w for w in widths))
    for row in rows:
        print(fmt(row))


def _read_jsonl(
    path: Path,
    *,
    with_line_numbers: bool = False,
    validate: _Validate | None = None,
) -> list:
    """Parse a JSONL file, skipping blank lines and // comments.

    Pass a Validate instance to check records against a schema.  Validate("error")
    raises ValueError listing all violations with line numbers; Validate("warn")
    prints the same information to stderr and continues.
    When with_line_numbers=True, returns list of (line_number, dict) tuples
    so callers can report errors with file positions.
    """
    numbered: list[tuple[int, dict]] = []
    for i, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("//"):
            continue
        numbered.append((i, json.loads(line)))

    if validate is not None:
        schema_obj = json.loads(validate.schema.read_text())
        validator = jsonschema.Draft7Validator(schema_obj)
        errors = [
            f"Line {i}: {error.message}"
            for i, record in numbered
            for error in validator.iter_errors(record)
        ]
        if errors:
            msg = "\n".join(errors)
            if validate.mode == "warn":
                print(
                    f"warning: {path.name} has schema violations:\n{msg}",
                    file=sys.stderr,
                )
            else:
                raise ValueError(msg)

    return numbered if with_line_numbers else [record for _, record in numbered]


def _git_is_clean(path: Path) -> bool:
    """Return True if path has no uncommitted changes according to git."""
    result = subprocess.run(
        ["git", "status", "--porcelain", str(path.resolve())],
        capture_output=True,
        text=True,
        cwd=EVALUATE_DIR,
    )
    return result.returncode == 0 and not result.stdout.strip()


@functools.lru_cache(maxsize=1)
def _load_schema_properties() -> Mapping[str, Any]:
    """Return DEFAULT_SCHEMA's top-level "properties" object, cached.

    Both _load_dataset_schemas and _load_metadata_schema read the same file; this
    collapses them to one read+parse instead of one per call.

    The Mapping return type marks the cached object read-only: every consumer here
    only reads it, and a shared cache that anyone could edit in place would leak
    one caller's edit into the next caller's read. Two limits are worth naming.
    The protection is static-only -- a type checker rejects an in-place edit, but
    nothing stops one at runtime -- and it is shallow, since the values are Any and
    a nested dict inside is still mutable. At runtime the object remains a plain
    dict, so json.dumps, jsonschema, and the LangSmith SDK keep working unchanged
    and no caller needs to unwrap it.
    """
    return json.loads(DEFAULT_SCHEMA.read_text()).get("properties", {})


def _load_dataset_schemas() -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Return (inputs_schema, outputs_schema) extracted from DEFAULT_SCHEMA."""
    props = _load_schema_properties()
    return props["inputs"], props["outputs"]


def _load_metadata_schema() -> Mapping[str, Any]:
    """Return the metadata schema extracted from DEFAULT_SCHEMA."""
    return _load_schema_properties()["metadata"]


def _apply_dataset_schemas(client: Client, dataset_id: Any) -> None:
    """Attach inputs/outputs schemas from DEFAULT_SCHEMA to an existing dataset."""
    inputs_schema, outputs_schema = _load_dataset_schemas()
    response = client.request_with_retries(
        "PATCH",
        f"/datasets/{dataset_id}",
        headers={**client._headers, "Content-Type": "application/json"},
        data=json.dumps(
            {
                "inputs_schema_definition": inputs_schema,
                "outputs_schema_definition": outputs_schema,
            }
        ).encode(),
    )
    langsmith_utils.raise_for_status_with_text(response)


def make_client() -> Client:
    # The Client targets the workspace associated with LANGSMITH_API_KEY.
    # To target a different workspace, pass its UUID via the workspace_id
    # parameter — there is no name-based workspace resolution in the SDK.
    api_key = tracing.LangsmithConfig.from_env().api_key
    if api_key is None:
        raise RuntimeError(
            "LANGSMITH_API_KEY environment variable not set. Cannot create LangSmith Client."
        )
    return Client(api_key=api_key)


# ── dataset subcommands ────────────────────────────────────────────────────────


def cmd_dataset_list(args: argparse.Namespace) -> None:
    client = make_client()
    datasets = list(client.list_datasets())
    if not datasets:
        print("No datasets found.")
        return
    headers = None if args.no_header else ("NAME", "UUID")
    _tabulate([(ds.name or "", str(ds.id)) for ds in datasets], headers=headers)


def cmd_dataset_create(args: argparse.Namespace) -> None:
    client = make_client()
    if client.has_dataset(dataset_name=args.name):
        print(f"Dataset '{args.name}' already exists.")
        sys.exit(1)
    else:
        inputs_schema, outputs_schema = _load_dataset_schemas()
        ds = client.create_dataset(
            dataset_name=args.name,
            # Copy on the way out. The loaders hand back a read-only view of a
            # cached object, while the SDK's signature asks for a dict it owns.
            inputs_schema=dict(inputs_schema),
            outputs_schema=dict(outputs_schema),
        )
        print(f"Created '{args.name}' (uuid: {ds.id}).")


def cmd_dataset_delete(args: argparse.Namespace) -> None:
    client = make_client()
    try:
        ds = client.read_dataset(dataset_name=args.name)
    except langsmith_utils.LangSmithNotFoundError:
        print(f"Dataset '{args.name}' not found.")
        sys.exit(1)
    client.delete_dataset(dataset_id=ds.id)
    print(f"Deleted '{args.name}'.")


def cmd_dataset_push(args: argparse.Namespace) -> None:
    local: Path = args.file
    client = make_client()

    try:
        numbered = _read_jsonl(
            local,
            with_line_numbers=True,
            validate=_Validate("error"),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    # A duplicate scenario_id is fatal rather than resolved. The id is the key
    # the whole module uses to diff, merge, pull and push, so pushing both
    # records would leave the remote dataset with two examples sharing one id
    # and corrupt it from that point on. Silently keeping one copy would hide
    # a malformed local file the operator needs to fix, so the push is refused
    # instead.
    duplicates = _duplicate_scenario_id_lines(numbered)
    if duplicates:
        print("\n".join(duplicates), file=sys.stderr)
        sys.exit(1)

    examples = [record for _, record in numbered]

    try:
        ds = client.read_dataset(dataset_name=args.remote)
    except langsmith_utils.LangSmithNotFoundError:
        inputs_schema, outputs_schema = _load_dataset_schemas()
        ds = client.create_dataset(
            dataset_name=args.remote,
            # Copy on the way out, as in cmd_dataset_create above.
            inputs_schema=dict(inputs_schema),
            outputs_schema=dict(outputs_schema),
        )
    _apply_dataset_schemas(client, ds.id)

    existing_ids = ScenarioId.existing_ids(client.list_examples(dataset_id=ds.id))
    to_add = [ex for ex in examples if ScenarioId.from_example(ex) not in existing_ids]
    for ex in to_add:
        client.create_example(
            inputs=ex["inputs"],
            outputs=ex["outputs"],
            metadata=ex.get("metadata"),
            dataset_id=ds.id,
        )
    print(
        f"Pushed {len(to_add)} new examples to '{args.remote}' ({len(examples) - len(to_add)} already present)."
    )


def cmd_dataset_pull(args: argparse.Namespace) -> None:
    local: Path = args.file

    if local.exists() and not args.force and not _git_is_clean(local):
        print(
            f"error: {local.name} has uncommitted changes. Commit first or pass --force.",
            file=sys.stderr,
        )
        sys.exit(1)

    client = make_client()
    ds = client.read_dataset(dataset_name=args.remote)

    keyed = [
        (ScenarioId.sort_key(e), e) for e in client.list_examples(dataset_id=ds.id)
    ]
    keyed.sort(key=lambda pair: pair[0])
    examples = [e for _, e in keyed]

    unlabeled = sum(1 for _, e in keyed if ScenarioId.is_unlabeled(e))
    if unlabeled:
        print(
            f"warning: {unlabeled} example(s) have no integer scenario_id; they will "
            "be pulled as unlabeled. Run 'example adopt' on them before the next "
            "'dataset push' or 'example update'.",
            file=sys.stderr,
        )

    if args.dry_run:
        print(f"Would pull {len(examples)} examples from '{args.remote}' to {local}.")
        return

    with local.open("w") as f:
        for ex in examples:
            f.write(
                json.dumps(
                    {
                        "metadata": ex.metadata,
                        "inputs": ex.inputs,
                        "outputs": ex.outputs,
                    }
                )
                + "\n"
            )

    print(f"Pulled {len(examples)} examples from '{args.remote}' to {local}.")


# TODO: the example record ({"metadata": ..., "inputs": ..., "outputs": ...}) and its
# metadata dict are passed around as plain dicts everywhere in this module. Consider
# giving them the same treatment as ScenarioId below: a small class each, so the shape
# and the metadata schema's required keys are enforced by the type rather than by
# convention at every call site.
def _load_examples(
    ref: str | Path,
    client: Client,
    *,
    validate: _Validate | None = None,
) -> list[dict]:
    """Load examples from a remote dataset name or local JSONL file."""
    if isinstance(ref, Path):
        return _read_jsonl(ref, validate=validate)
    ds = client.read_dataset(dataset_name=ref)
    return [
        {"metadata": ex.metadata, "inputs": ex.inputs, "outputs": ex.outputs}
        for ex in client.list_examples(dataset_id=ds.id)
    ]


_T = TypeVar("_T")


class ScenarioId(int):
    """The stable key used to diff, merge, and pull/push examples between the
    local JSONL file and the remote LangSmith dataset.

    Wraps a plain int so callers stop re-deriving "is this actually a valid
    scenario_id" by hand: metadata is free-form JSON until schema-validated, so
    a scenario_id read off an example may be a string, a bool, or missing
    entirely. Construct it only through `parse`/`from_metadata`/`from_example`,
    which fold all of those into `None` ("unlabeled") instead of a value that
    looks numeric but isn't.
    """

    def __new__(cls, value: int) -> ScenarioId:
        if type(value) is not int:
            raise TypeError(
                f"ScenarioId must be constructed from a plain int, not "
                f"{type(value).__name__} ({value!r}); use ScenarioId.parse() to "
                "convert an untrusted value instead."
            )
        return super().__new__(cls, value)

    @classmethod
    def parse(cls, value: Any) -> ScenarioId | None:
        """Return a ScenarioId for an int or whole-number float, else None.

        The metadata schema's "integer" type accepts a JSON number with no
        fractional part (e.g. 5.0), so this must too or a schema-valid
        scenario_id would be silently treated as unlabeled. bool doesn't count,
        even though it's an int subclass in Python.
        """
        if isinstance(value, cls):
            # Idempotent: parse(already-a-ScenarioId) returns it unchanged instead of
            # raising, since ScenarioId's own __new__ rejects non-plain-int values
            # (including ScenarioId itself, since type(value) is not int for it).
            return value
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            # Narrow to a plain int first. ScenarioId.__new__ rejects int subclasses
            # such as IntEnum members, and parse's contract is to return None for
            # anything unusable rather than to raise. The float branch below narrows
            # for the same reason.
            return cls(int(value))
        if isinstance(value, float) and value.is_integer():
            return cls(int(value))
        return None

    # TODO: this reaches into a metadata dict rather than a raw value (unlike
    # parse above). If Metadata (the other half of the ExampleRecord TODO on
    # _load_examples) is ever built, this belongs there as `.scenario_id`, not
    # here.
    @classmethod
    def from_metadata(cls, metadata: dict | None) -> ScenarioId | None:
        """Extract and parse scenario_id out of an example's metadata dict."""
        return cls.parse((metadata or {}).get("scenario_id"))

    # TODO: this reaches into a whole example dict rather than just a metadata
    # dict (unlike parse/from_metadata above). If ExampleRecord (see the TODO on
    # _load_examples) is ever built, this belongs there as `.scenario_id`/
    # `.scenario_id_or(default)`, not here — along with partition and sort_key
    # below, which have the same problem.
    @classmethod
    def from_example(cls, example: dict) -> ScenarioId:
        """Return the example's scenario_id, raising if it carries none.

        This is what the local JSONL path wants: those records are schema-validated
        and must always have one. Examples authored by hand in the LangSmith web UI
        frequently do not — callers reading a remote dataset should use
        `from_example_or` instead and handle the unlabeled examples explicitly rather
        than crashing on the first one.
        """
        sc_id = cls.from_metadata(example.get("metadata"))
        if sc_id is None:
            raise ValueError(
                f"Example is missing scenario_id in metadata: {_unlabeled_label(example)}"
            )
        return sc_id

    @classmethod
    def from_example_or(cls, example: dict, default: _T) -> ScenarioId | _T:
        """Return the example's scenario_id, or default when it carries none.

        Examples authored by hand in the LangSmith web UI frequently lack a
        scenario_id, so callers reading a remote dataset should use this and handle
        the unlabeled examples explicitly, rather than `from_example` crashing on the
        first one.
        """
        sc_id = cls.from_metadata(example.get("metadata"))
        return default if sc_id is None else sc_id

    # TODO: same as from_example above — this operates on whole example dicts, not
    # just ScenarioId's own metadata/value inputs. It'd move to ExampleRecord too,
    # if that's ever built.
    @classmethod
    def partition(
        cls, examples: list[dict]
    ) -> tuple[dict[ScenarioId, dict], list[dict]]:
        """Split examples into a {scenario_id: example} map plus the unlabeled ones.

        A duplicate scenario_id silently keeps only the last example that has it.
        """
        by_id: dict[ScenarioId, dict] = {}
        unlabeled: list[dict] = []
        for ex in examples:
            sc_id = cls.from_metadata(ex.get("metadata"))
            if sc_id is None:
                unlabeled.append(ex)
            else:
                by_id[sc_id] = ex
        return by_id, unlabeled

    @classmethod
    def existing_ids(cls, examples: Iterable[Any]) -> set[ScenarioId]:
        """Return the labeled ScenarioIds across a collection of examples.

        Each example need only expose a `.metadata` attribute (e.g. LangSmith SDK
        Example objects), unlike from_example/partition which expect dicts.
        """
        return {
            sc_id
            for ex in examples
            if (sc_id := cls.from_metadata(ex.metadata)) is not None
        }

    # TODO: same as from_example/partition above — this reaches into a whole
    # example object rather than just metadata (here a LangSmith SDK Example,
    # attribute access rather than a dict). Move to ExampleRecord alongside them
    # if that's ever built.
    @classmethod
    def sort_key(cls, e: Any) -> tuple[int, int | str]:
        """Sort key: labeled examples by scenario_id, unlabeled by example id."""
        sc_id = cls.from_metadata(e.metadata)
        if sc_id is not None:
            return (0, sc_id)
        return (1, str(e.id))

    # TODO: same as sort_key above - this reaches into a whole example object
    # rather than just metadata. Move to ExampleRecord alongside them if that is
    # ever built.
    @classmethod
    def is_unlabeled(cls, e: Any) -> bool:
        """Return True when e carries no integer scenario_id.

        Callers used to infer this from the leading element of sort_key's tuple,
        which coupled them to an encoding that is private to sort_key.
        """
        return cls.from_metadata(e.metadata) is None


def _query_text(example: dict) -> str:
    """Return example's inputs.query coerced to a stripped string.

    inputs.query is schema-required to be a string, but adopt and diff both run on
    UI-authored examples before anything has schema-validated them. A non-string
    value therefore has to degrade into something displayable rather than crash,
    so it is stringified. A falsy value becomes the empty string so that callers
    can test emptiness without separately handling None.
    """
    raw_query = (example.get("inputs") or {}).get("query")
    return raw_query.strip() if isinstance(raw_query, str) else str(raw_query or "")


def _query_preview(example: dict) -> str:
    """Return a short single-line preview of an example's question.

    inputs.query is schema-required to be a string, but adopt/diff run on
    UI-authored examples before they're schema-validated, so a non-string
    value here must produce a garbled preview, not a crash.
    """
    query = _query_text(example)
    if not query:
        return "<empty query>"
    return query[:60] + "..." if len(query) > 60 else query


def _unlabeled_label(example: dict) -> str:
    """Describe an example that carries no scenario_id, for diff output."""
    return f"(no scenario_id) {_query_preview(example)}"


def _adopt_metadata(example: dict, scenario_id: int) -> dict:
    """Build the metadata block for an unlabeled example, keyed off its inputs.

    city and state come from the example's own inputs so that the metadata and the
    inputs cannot disagree — this overwrites any city/state the UI already set on
    metadata. Any other key the UI already set (dataset_split included) is
    preserved, not dropped.
    """
    inputs = example.get("inputs") or {}
    city = inputs.get("city")
    state = inputs.get("state")
    metadata = dict(example.get("metadata") or {})
    metadata["dataset_split"] = metadata.get("dataset_split") or ["base"]
    metadata["city"] = city
    metadata["tags"] = [f"city-{city if city else 'None'}", f"state-{state}"]
    metadata["state"] = state
    metadata["scenario_id"] = scenario_id
    return metadata


def _adopt_warnings(
    example: dict,
    validator: jsonschema.Draft7Validator | None = None,
    metadata: dict | None = None,
) -> list[str]:
    """Flag content problems common in UI-authored examples, for a human to review.

    Adoption only assigns metadata; it never edits inputs or outputs, because
    repairing them is a judgement call.  These warnings say where to look.

    validator defaults to a fresh one built from the metadata schema; callers
    checking many examples (e.g. cmd_example_adopt) should build it once and
    pass it in instead of re-parsing the schema per example.
    """
    warnings: list[str] = []
    query = _query_text(example)
    if not query:
        warnings.append("inputs.query is empty")
    reference_conversation = (example.get("outputs") or {}).get(
        "reference_conversation"
    )
    if reference_conversation is not None and not isinstance(
        reference_conversation, list
    ):
        warnings.append("outputs.reference_conversation is not a list")
        reference_conversation = []
    blank = sum(
        1
        for msg in reference_conversation or []
        if isinstance(msg, dict) and not _message_text(msg.get("content")).strip()
    )
    if blank:
        warnings.append(f"{blank} reference_conversation message(s) have empty content")

    if metadata is None:
        # Fall back to a placeholder id. Callers that have not assigned one yet
        # cannot supply the real metadata, and validating against a placeholder is
        # still worth more than skipping the schema check entirely. Callers that
        # have the real object should pass it so that any rule keyed on
        # scenario_id is checked against the value actually uploaded.
        metadata = _adopt_metadata(example, scenario_id=0)
    if validator is None:
        validator = jsonschema.Draft7Validator(_load_metadata_schema())
    for error in validator.iter_errors(metadata):
        warnings.append(f"adopted metadata would be schema-invalid: {error.message}")

    return warnings


_EXAMPLE_DIFF_FIELDS = ("inputs", "outputs", "metadata")


def _example_content_diff(left: dict, right: dict) -> list[str]:
    """Return unified diff lines for every field that differs between two example dicts.

    Compares inputs, outputs, and metadata field by field so that callers can see
    exactly what changed rather than diffing a serialised blob.  Returns an empty
    list when the examples are content-identical.
    """
    lines: list[str] = []
    for key in _EXAMPLE_DIFF_FIELDS:
        left_val = left.get(key)
        right_val = right.get(key)
        if left_val == right_val:
            continue
        left_text = json.dumps(left_val, indent=2, sort_keys=True)
        right_text = json.dumps(right_val, indent=2, sort_keys=True)
        lines.extend(
            difflib.unified_diff(
                left_text.splitlines(keepends=True),
                right_text.splitlines(keepends=True),
                fromfile=f"left/{key}",
                tofile=f"right/{key}",
            )
        )
    return lines


def cmd_dataset_diff(args: argparse.Namespace) -> None:
    client = make_client()
    try:
        left = _load_examples(args.left, client, validate=_Validate("error"))
        right = _load_examples(args.right, client, validate=_Validate("error"))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    left_by_id, left_unlabeled = ScenarioId.partition(left)
    right_by_id, right_unlabeled = ScenarioId.partition(right)

    only_left = sorted(left_by_id.keys() - right_by_id.keys())
    only_right = sorted(right_by_id.keys() - left_by_id.keys())
    common = sorted(left_by_id.keys() & right_by_id.keys())

    found_diff = False
    for sid in only_left:
        print(f"< scenario_id={sid}")
        found_diff = True
    for ex in left_unlabeled:
        print(f"< {_unlabeled_label(ex)}")
        found_diff = True
    for sid in only_right:
        print(f"> scenario_id={sid}")
        found_diff = True
    for ex in right_unlabeled:
        print(f"> {_unlabeled_label(ex)}")
        found_diff = True
    for sid in common:
        diff_lines = _example_content_diff(left_by_id[sid], right_by_id[sid])
        if diff_lines:
            print(f"~ scenario_id={sid}  [content differs]")
            for line in diff_lines:
                print("  " + line.rstrip("\n"))
            found_diff = True

    if not found_diff:
        print("No differences.")


def cmd_dataset_merge(args: argparse.Namespace) -> None:
    client = make_client()
    try:
        source_examples = _load_examples(
            args.source, client, validate=_Validate("error")
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    target_ds = client.read_dataset(dataset_name=args.target)
    _apply_dataset_schemas(client, target_ds.id)
    existing = list(client.list_examples(dataset_id=target_ds.id))
    existing_ids = ScenarioId.existing_ids(existing)

    # _load_examples doesn't schema-validate a remote source, so it may contain
    # examples with no scenario_id (e.g. authored in the LangSmith UI); from_example
    # with no default would raise ValueError on those instead of merging cleanly.
    scenario_ids = [ScenarioId.from_example_or(ex, None) for ex in source_examples]
    unlabeled = sum(1 for sc_id in scenario_ids if sc_id is None)
    if unlabeled:
        print(
            f"warning: {unlabeled} source example(s) have no integer scenario_id and "
            "will be merged unconditionally; run 'example adopt' on the source first "
            "to avoid duplicates.",
            file=sys.stderr,
        )

    to_add = [
        ex
        for ex, sc_id in zip(source_examples, scenario_ids)
        if sc_id not in existing_ids
    ]
    for ex in to_add:
        client.create_example(
            inputs=ex["inputs"],
            outputs=ex["outputs"],
            metadata=ex.get("metadata"),
            dataset_id=target_ds.id,
        )
    print(
        f"Merged {len(to_add)} new examples into '{args.target}' ({len(source_examples) - len(to_add)} already present)."
    )


def _duplicate_scenario_id_lines(
    numbered: list[tuple[int, dict]],
) -> list[str]:
    """Return one report line per duplicated scenario_id in numbered records.

    A duplicate scenario_id is an error, not a warning: ScenarioId.partition and
    ScenarioId.existing_ids both collapse it silently, and JSON Schema cannot
    express uniqueness across records, which is why the check lives here rather
    than in the schema. Records with an absent or unparseable scenario_id are
    skipped, exactly as everywhere else in this module, so two unlabeled records
    are not duplicates of each other.
    """
    first_seen: dict[ScenarioId, int] = {}
    duplicates: list[str] = []
    for line_no, record in numbered:
        sc_id = ScenarioId.from_metadata(record.get("metadata"))
        if sc_id is None:
            continue
        if sc_id in first_seen:
            duplicates.append(
                f"Line {line_no}: duplicate scenario_id {sc_id} "
                f"(also on line {first_seen[sc_id]})"
            )
        else:
            first_seen[sc_id] = line_no
    return duplicates


def cmd_dataset_validate(args: argparse.Namespace) -> None:
    try:
        numbered = _read_jsonl(
            args.file,
            with_line_numbers=True,
            validate=_Validate("error", schema=args.schema),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)

    duplicates = _duplicate_scenario_id_lines(numbered)
    if duplicates:
        print("\n".join(duplicates), file=sys.stderr)
        sys.exit(1)

    print(f"All records in {args.file} are valid.")


# ── example subcommands ───────────────────────────────────────────────────────


def cmd_example_list(args: argparse.Namespace) -> None:
    client = make_client()
    ds = client.read_dataset(dataset_name=args.dataset)
    examples = list(client.list_examples(dataset_id=ds.id))

    rows = []
    for ex in sorted(examples, key=ScenarioId.sort_key):
        sc_id = ScenarioId.from_metadata(ex.metadata)
        sid = str(sc_id if sc_id is not None else "?").rjust(4)
        tags = str((ex.metadata or {}).get("tags", []))
        query = (ex.inputs or {}).get("query", "")[:80]
        rows.append((sid, tags, query))
    headers = None if args.no_header else ("ID", "TAGS", "QUERY")
    _tabulate(rows, headers=headers)


def cmd_example_show(args: argparse.Namespace) -> None:
    ref = args.dataset
    if isinstance(ref, Path):
        examples = _read_jsonl(ref, validate=_Validate("warn"))
    else:
        examples = _load_examples(ref, make_client())

    matches = [
        ex
        for ex in examples
        if ScenarioId.from_example_or(ex, None) == args.scenario_id
    ]
    if not matches:
        print(f"Example {args.scenario_id} not found.", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(matches[0], indent=2))


def cmd_example_append(args: argparse.Namespace) -> None:
    local: Path = args.file
    client = make_client()
    ds = client.read_dataset(dataset_name=args.dataset)

    try:
        examples = _read_jsonl(local, validate=_Validate("error"))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
    for ex in examples:
        client.create_example(
            inputs=ex["inputs"],
            outputs=ex["outputs"],
            metadata=ex.get("metadata"),
            dataset_id=ds.id,
        )
    print(f"Appended {len(examples)} examples to '{args.dataset}'.")


def cmd_example_remove(args: argparse.Namespace) -> None:
    client = make_client()
    ds = client.read_dataset(dataset_name=args.dataset)
    examples = list(client.list_examples(dataset_id=ds.id))
    matches = [
        ex
        for ex in examples
        if ScenarioId.from_metadata(ex.metadata) == args.scenario_id
    ]
    if not matches:
        print(f"Example {args.scenario_id} not found.", file=sys.stderr)
        sys.exit(1)
    client.delete_example(matches[0].id)
    print(f"Removed example {args.scenario_id} from '{args.dataset}'.")


def cmd_example_adopt(args: argparse.Namespace) -> None:
    """Assign scenario_ids to remote examples that were authored in the LangSmith UI.

    Examples created in the browser carry no scenario_id, which is the stable key the
    rest of the tooling diffs and merges on.  Neither push (which only creates) nor
    example update (which looks its target up by scenario_id) can label them, so this
    fills the gap by patching metadata onto the existing examples in place.
    """
    client = make_client()
    ds = client.read_dataset(dataset_name=args.dataset)
    remote = sorted(
        client.list_examples(dataset_id=ds.id),
        key=lambda e: _as_utc(e.created_at) if e.created_at else _EPOCH,
    )
    records = [
        {"metadata": ex.metadata, "inputs": ex.inputs, "outputs": ex.outputs}
        for ex in remote
    ]

    by_id, unlabeled = ScenarioId.partition(records)
    next_id = (
        args.start_id if args.start_id is not None else (max(by_id) + 1 if by_id else 0)
    )

    if unlabeled:
        conflicts = sorted(set(range(next_id, next_id + len(unlabeled))) & by_id.keys())
        if conflicts:
            print(
                f"error: scenario_id(s) {conflicts} starting from --start-id={next_id} "
                f"would collide with existing examples in '{args.dataset}'.",
                file=sys.stderr,
            )
            sys.exit(1)

    verb = "Would assign" if args.dry_run else "Assigned"
    validator = jsonschema.Draft7Validator(_load_metadata_schema())

    adopted = 0
    for ex, record in zip(remote, records):
        if ScenarioId.from_metadata(record.get("metadata")) is not None:
            continue
        metadata = _adopt_metadata(record, next_id + adopted)
        adopted += 1
        print(f"{verb} scenario_id={metadata['scenario_id']}: {_query_preview(record)}")
        for warning in _adopt_warnings(record, validator, metadata):
            print(
                f"  warning: scenario_id={metadata['scenario_id']}: {warning}",
                file=sys.stderr,
            )
        if not args.dry_run:
            client.update_example(example_id=ex.id, metadata=metadata)

    if not adopted:
        print(f"No unlabeled examples in '{args.dataset}'.")
        return
    print(f"{verb} {adopted} scenario_id(s) in '{args.dataset}'.")
    if not args.dry_run:
        print("Run 'dataset pull' to bring the labeled examples into the local file.")


def cmd_example_update(args: argparse.Namespace) -> None:
    local_examples = {
        sid: ex
        for ex in _read_jsonl(args.file, validate=_Validate("warn"))
        if (sid := ScenarioId.from_example_or(ex, None)) is not None
    }
    if args.scenario_id not in local_examples:
        print(f"Example {args.scenario_id} not found in {args.file}.", file=sys.stderr)
        sys.exit(1)
    patch = local_examples[args.scenario_id]

    client = make_client()
    ds = client.read_dataset(dataset_name=args.dataset)
    remote = list(client.list_examples(dataset_id=ds.id))
    matches = [
        ex for ex in remote if ScenarioId.from_metadata(ex.metadata) == args.scenario_id
    ]
    if not matches:
        print(
            f"Example {args.scenario_id} not found in '{args.dataset}'.",
            file=sys.stderr,
        )
        sys.exit(1)
    client.update_example(
        example_id=matches[0].id,
        inputs=patch.get("inputs"),
        outputs=patch.get("outputs"),
        metadata=patch.get("metadata"),
    )
    print(f"Updated example {args.scenario_id} in '{args.dataset}'.")


# ── experiment subcommands ─────────────────────────────────────────────────────


def _message_text(content: Any) -> str:
    """Extract human-readable text from a chat message 'content' field.

    Content may be a plain string or a list of content blocks.  Only text
    blocks are kept, so reasoning signatures and other structured payloads are
    dropped.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                if block.get("text"):
                    parts.append(block["text"])
        return "\n".join(parts)
    return ""


_TRANSCRIPT_ROLES = frozendict({"human": "User", "ai": "Assistant"})


def _render_transcript(messages: Any) -> str:
    """Render a chat message list as a blockquoted User/Assistant transcript.

    Internal tool (RAG retrieval) and system messages are dropped so only the
    human/assistant conversation remains.  Each turn is a markdown blockquote
    with a bold role label; turns are separated by a blank quote line.
    """
    blocks = []
    for m in messages or []:
        label = _TRANSCRIPT_ROLES.get(m.get("role") or m.get("type"))
        if label is None:
            continue
        text = _message_text(m.get("content")).strip()
        if not text:
            continue
        body = f"**{label}:** {text}"
        blocks.append("\n".join("> " + line for line in body.splitlines()))
    return "\n>\n".join(blocks)


# Registry of PII checks for exported transcripts. Each entry maps a category
# name to a compiled pattern; add a new check by appending one line here and
# _scan_pii picks it up automatically. Matching is intentionally broad — this
# is a warn-only safety net, not a redactor, so false positives are acceptable.
_PII_PATTERNS: dict[str, re.Pattern] = {
    "email": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "phone": re.compile(r"\b(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b"),
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "street_address": re.compile(
        r"\b\d{1,6}\s+(?:[A-Za-z]+\s){0,3}"
        r"(?:Street|St|Avenue|Ave|Boulevard|Blvd|Road|Rd|Drive|Dr|Lane|Ln|"
        r"Court|Ct|Way|Place|Pl|Terrace|Ter|Circle|Cir)\b",
        re.IGNORECASE,
    ),
    "po_box": re.compile(r"\bP\.?\s?O\.?\s?Box\s+\d+\b", re.IGNORECASE),
    "credit_card": re.compile(r"\b(?:\d[ -]?){13,16}\b"),
    "ip_address": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
}


def _scan_pii(text: str) -> dict[str, list[str]]:
    """Return {category: sorted unique matches} for every PII pattern that hits.

    Categories with no matches are omitted. Extend _PII_PATTERNS to add checks.
    """
    findings: dict[str, list[str]] = {}
    for label, pattern in _PII_PATTERNS.items():
        matches = sorted(
            {m if isinstance(m, str) else m[0] for m in pattern.findall(text)}
        )
        if matches:
            findings[label] = matches
    return findings


def _warn_pii(findings: dict[str, list[str]], path: Path) -> None:
    """Print a stderr summary of detected PII. Warn-only; never raises or blocks."""
    if not findings:
        return
    total = sum(len(v) for v in findings.values())
    print(
        f"warning: {path.name} may contain PII ({total} potential match(es)); "
        "review before sharing or committing:",
        file=sys.stderr,
    )
    for label, matches in findings.items():
        preview = ", ".join(matches[:5])
        more = f" (+{len(matches) - 5} more)" if len(matches) > 5 else ""
        print(f"  {label}: {len(matches)} unique — {preview}{more}", file=sys.stderr)


def cmd_experiment_markdown(args: argparse.Namespace) -> None:
    """Export an experiment/project's root-run conversations to a markdown file.

    Reads every root run (execution_order=1) of the named project, the same way
    'experiment results' does, and renders each run's input messages as a
    human-readable User/Assistant transcript with its city/state.
    """
    local: Path = args.file

    if local.exists() and not args.force and not _git_is_clean(local):
        print(
            f"error: {local.name} has uncommitted changes. Commit first or pass --force.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Bound the query to the requested window. Reaching past the retention
    # ceiling can't surface older traces, so clamp and warn rather than imply
    # the extra days returned anything.
    days = args.days
    if days > RETENTION_DAYS:
        print(
            f"warning: --days {days} exceeds the {RETENTION_DAYS}-day LangSmith "
            f"retention window; clamping to {RETENTION_DAYS}.",
            file=sys.stderr,
        )
        days = RETENTION_DAYS
    start_time = datetime.now(timezone.utc) - timedelta(days=days)

    client = make_client()
    p: TracerSessionResult = read_project(client, args.experiment)
    runs: list[Run] = sorted(
        asyncio.run(
            query_runs(client, p, "START_TIME", "INPUTS", min_start_time=start_time)
        ),
        key=lambda r: r.start_time or datetime.min.replace(tzinfo=timezone.utc),
    )

    lines = [
        f"# Traces from `{p.name}`",
        "",
        f"Project ID: `{p.id}`  ",
        f"Window: last {days} days (since {start_time.isoformat()})  ",
        f"Total examples: {len(runs)}",
        "",
        "---",
        "",
    ]
    for i, run in enumerate(runs, 1):
        inputs = run.inputs or {}
        lines += [
            f"## Example {i}",
            "",
            f"- **city:** `{inputs.get('city')}`",
            f"- **state:** `{inputs.get('state')}`",
            f"- **run id:** `{run.id}`",
            f"- **time:** {run.start_time.isoformat() if run.start_time else '?'}",
            "",
            "**transcript:**",
            "",
            _render_transcript(inputs.get("messages")),
            "",
            "---",
            "",
        ]

    document = "\n".join(lines)
    # Warn-only PII scan: these are real production conversations, so flag
    # likely PII before the file is shared or committed, but never block.
    _warn_pii(_scan_pii(document), local)

    if args.dry_run:
        print(f"Would write {len(runs)} examples from '{p.name}' to {local}.")
        return

    local.write_text(document)
    print(f"Wrote {len(runs)} examples from '{p.name}' to {local}.")


def cmd_experiment_list(args: argparse.Namespace) -> None:
    client = make_client()
    ds = client.read_dataset(dataset_name=args.dataset)
    projects = list(client.list_projects(reference_dataset_id=ds.id))
    if not projects:
        print("No experiments found.")
        return
    headers = None if args.no_header else ("NAME", "UUID")
    _tabulate([(p.name or "", str(p.id)) for p in projects], headers=headers)


def _index_feedback_by_run(client: Any, run_ids: list) -> dict[str, list]:
    """Return {str(run_id): [feedback, ...]} for the given run IDs."""
    fb_by_run: dict[str, list] = {}
    for fb in client.list_feedback(run_ids=run_ids):
        fb_by_run.setdefault(str(fb.run_id), []).append(fb)
    return fb_by_run


def _index_scenario_ids(
    client: Any, example_ids: list, default: int = -1
) -> dict[str, int]:
    """Return {str(example_id): scenario_id} fetched from example metadata.

    default is used both when scenario_id is absent and when it's present but
    unparseable (e.g. an explicit null, the shape the LangSmith UI produces).
    """
    return {
        str(ex.id): sc_id
        if (sc_id := ScenarioId.from_metadata(ex.metadata)) is not None
        else default
        for ex in client.list_examples(example_ids=example_ids)
    }


def _experiment_scores(
    client: Client, runs: list[Run]
) -> tuple[int, dict[str, tuple[float, float]]]:
    """Return (run_count, {evaluator_key: (mean, pstdev)}) for an experiment.

    read_project does not reliably populate run_count or feedback_stats, so
    we count runs and aggregate scores from the root runs and their feedback.
    """

    run_ids: list[str] = [r.id for r in runs if r.id]
    if not run_ids:
        return 0, {}
    raw: dict[str, list[float]] = {}
    for fb in client.list_feedback(run_ids=run_ids):
        if fb.score is not None:
            raw.setdefault(fb.key, []).append(float(fb.score))
    return len(runs), {
        k: (statistics.mean(v), statistics.pstdev(v)) for k, v in raw.items()
    }


def cmd_experiment_show(args: argparse.Namespace) -> None:
    client = make_client()
    p: TracerSessionResult = read_project(client, args.experiment)
    runs: list[Run] = asyncio.run(query_runs(client, p))
    run_count, scores = _experiment_scores(client, runs)
    print(
        json.dumps(
            {
                "name": p.name,
                "id": str(p.id),
                "start_time": str(p.start_time),
                "end_time": str(p.end_time),
                "run_count": run_count,
                "feedback_stats": {
                    k: {"mean": round(mean, 4), "std": round(std, 4)}
                    for k, (mean, std) in scores.items()
                },
            },
            indent=2,
        )
    )


def cmd_experiment_compare(args: argparse.Namespace) -> None:
    client = make_client()
    p1: TracerSessionResult = read_project(client, args.experiment1)
    p2: TracerSessionResult = read_project(client, args.experiment2)
    with asyncio.Runner() as runner:
        n1, scores1 = _experiment_scores(client, runner.run(query_runs(client, p1)))
        n2, scores2 = _experiment_scores(client, runner.run(query_runs(client, p2)))

    def fmt(entry: tuple[float, float] | None) -> str:
        if entry is None:
            return "—"
        mean, std = entry
        return f"{mean:.1%} (σ={std:.1%})"

    all_keys = sorted(scores1.keys() | scores2.keys())
    rows: list[tuple[str, ...]] = [("runs", str(n1), str(n2))]
    for key in all_keys:
        rows.append((key, fmt(scores1.get(key)), fmt(scores2.get(key))))

    _tabulate(
        rows,
        headers=("METRIC", p1.name or args.experiment1, p2.name or args.experiment2),
    )


def cmd_experiment_results(args: argparse.Namespace) -> None:
    client = make_client()
    p: TracerSessionResult = read_project(client, args.experiment)
    for run in asyncio.run(
        query_runs(client, p, "INPUTS", "OUTPUTS", "FEEDBACK_STATS")
    ):
        print(
            json.dumps(
                {
                    "run_id": str(run.id),
                    "inputs": run.inputs,
                    "outputs": run.outputs,
                    "feedback": (
                        {
                            key: stats.to_dict()
                            for key, stats in run.feedback_stats.items()
                        }
                        if run.feedback_stats is not None
                        else None
                    ),
                }
            )
        )


def cmd_experiment_stats(args: argparse.Namespace) -> None:
    """Print per-scenario consistency stats with ASCII score distributions."""
    client = make_client()
    p: TracerSessionResult = read_project(client, args.experiment)
    runs: list[Run] = asyncio.run(
        query_runs(client, p, "REFERENCE_EXAMPLE_ID", "INPUTS")
    )
    if not runs:
        print("No runs found.")
        return

    run_ids = [run.id for run in runs]
    fb_by_run = _index_feedback_by_run(client, run_ids)

    runs_by_example: dict[str, list] = {}
    for run in runs:
        runs_by_example.setdefault(str(run.reference_example_id), []).append(run)

    scenario_id_by_example = _index_scenario_ids(
        client, list(runs_by_example.keys()), default=-1
    )

    scenarios = []
    for example_id, example_runs in sorted(
        runs_by_example.items(),
        key=lambda item: scenario_id_by_example.get(item[0], 0),
    ):
        q = str((example_runs[0].inputs or {}).get("query", ""))
        sc_id = scenario_id_by_example.get(example_id, 0)
        label = f'"{q[:68]}{"..." if len(q) > 68 else ""}"'
        scores: dict[str, list[float]] = {}
        for run in example_runs:
            for fb in fb_by_run.get(str(run.id), []):
                if fb.score is not None:
                    scores.setdefault(fb.key, []).append(float(fb.score))
        scenarios.append(
            ScenarioResult(label=label, scenario_id=int(sc_id), scores=scores)
        )

    print_consistency_stats(scenarios, evaluators=args.evaluator or None)


# ── run subcommands ────────────────────────────────────────────────────────────


def _parse_stopgaps(prompt_path: Path) -> list[dict[str, Any]]:
    """Parse STOPGAP entries from a system prompt markdown file.

    Returns a list of dicts with:
      label   — human-readable label (markdown links stripped)
      targets — verbatim quoted phrases to substring-match in retrieved text
    """
    lines = prompt_path.read_text().splitlines()
    stopgaps: list[dict[str, Any]] = []
    i = 0
    while i < len(lines):
        m = re.match(r"^- \*\*STOPGAP — (.+?)\.\*\*(.*)", lines[i])
        if m:
            label = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", m.group(1))
            targets: list[str] = re.findall(r'"([^"]+)"', m.group(2))
            j = i + 1
            while j < len(lines) and lines[j].startswith("  "):
                targets.extend(re.findall(r'"([^"]+)"', lines[j]))
                j += 1
            stopgaps.append({"label": label, "targets": targets})
            i = j
        else:
            i += 1
    return stopgaps


_CORPUS_DIR = EVALUATE_DIR.parent / "scripts" / "documents"
_MIN_SEGMENT_LEN = 10  # ignore fragments shorter than this when checking elided quotes


def _target_segments(target: str) -> list[str]:
    """Split a STOPGAP target on '...' into the verbatim segments worth matching.

    Targets may use '...' to elide text; the clauses around the ellipsis may not
    be adjacent in the source, so each is matched independently.  Segments shorter
    than _MIN_SEGMENT_LEN chars are dropped to avoid false matches on punctuation
    fragments.  Returned segments preserve case; match case-insensitively.
    """
    return [
        s.strip() for s in target.split("...") if len(s.strip()) >= _MIN_SEGMENT_LEN
    ]


def _target_in_text(target: str, text: str) -> bool:
    """True if every verbatim segment of a STOPGAP target appears in text.

    Matching is case-insensitive; callers should whitespace-normalize text so
    that quotes spanning line-breaks still match.  A target with no segment that
    clears _MIN_SEGMENT_LEN never matches.
    """
    segments = _target_segments(target)
    lowered = text.lower()
    return bool(segments) and all(seg.lower() in lowered for seg in segments)


def _any_target_hit(targets: list[str], chunks: list[str]) -> bool:
    """True if any STOPGAP target appears in any chunk.

    Chunks should already be whitespace-normalized. Shared by the trace check
    and the live re-query so the two probes match retrieved text identically.
    """
    return any(_target_in_text(t, c) for c in chunks for t in targets)


def _check_stopgaps_against_corpus(
    stopgaps: list[dict[str, Any]],
    corpus_dir: Path,
    log: logging.Logger,
) -> None:
    """Warn if any STOPGAP target phrase (or segment) is absent from the local corpus.

    Targets may contain '...' to elide text; each non-empty segment around the
    ellipsis is checked independently, since the surrounding clauses may not be
    adjacent in the source file.  Segments shorter than _MIN_SEGMENT_LEN chars
    are skipped to avoid false positives from punctuation fragments.

    This is a sanity check, not a hard failure — a mismatch means the STOPGAP
    may have been transcribed incorrectly or the corpus has since been updated.
    """
    corpus_files = sorted(corpus_dir.rglob("*.txt"))
    if not corpus_files:
        log.warning(
            "No corpus .txt files found under %s — skipping corpus check", corpus_dir
        )
        return

    # Collapse all whitespace runs to a single space so multi-line statutory text
    # matches single-line STOPGAP quotes that span paragraph line-breaks.
    raw = "\n".join(f.read_text() for f in corpus_files)
    corpus_text = re.sub(r"\s+", " ", raw).lower()
    log.info("Corpus check: loaded %d file(s) from %s", len(corpus_files), corpus_dir)

    any_miss = False
    for sg in stopgaps:
        for target in sg["targets"]:
            for seg in _target_segments(target):
                if seg.lower() not in corpus_text:
                    log.warning(
                        "STOPGAP corpus mismatch — segment not found verbatim in local "
                        "corpus.\n"
                        "  The retrieval probe will also report a false miss for this "
                        "target.\n"
                        "  Fix: update the STOPGAP quote to match the corpus exactly, or "
                        "shorten the target to a verbatim phrase.\n"
                        "  STOPGAP : %s\n"
                        "  segment : %r",
                        sg["label"],
                        seg[:120],
                    )
                    any_miss = True

    if not any_miss:
        log.info(
            "Corpus check passed — all STOPGAP target segments found verbatim in corpus"
        )


class _ExperimentTraces(NamedTuple):
    """Everything the STOPGAP check needs from one experiment's runs.

    queries          — unique RAG query strings issued as tool calls.
    runs_by_id       — root run ID → ``{"example_id": str, "responses": [str, ...]}``.
    latest_run_time  — latest root-run start time, or None.
    """

    queries: list[str]
    runs_by_id: dict[str, dict[str, Any]]
    latest_run_time: datetime | None


def _collect_experiment_traces(client: Client, experiment: str) -> _ExperimentTraces:
    """Collect an experiment's tool queries, RAG responses, and latest run time.

    Consolidates what were three separate scans of the same experiment — each
    re-reading the project and re-paginating the run set — into one project read,
    one root-run pass, and one tool-run pass.

    Each dataset example is run multiple times (``--num-repetitions``); every
    repetition is a distinct root run sharing the example's
    ``reference_example_id``. Grouping by root run keeps each repetition as an
    independent retrieval sample, while ``example_id`` carries the scenario link
    used for per-STOPGAP filtering downstream.
    """
    p: TracerSessionResult = read_project(client, experiment)

    run_to_example: dict[str, str] = {}
    latest_run_time: datetime | None = None
    with asyncio.Runner() as runner:
        roots: list[Run] = runner.run(
            query_runs(client, p, "REFERENCE_EXAMPLE_ID", "START_TIME")
        )
        tools: list[Run] = runner.run(
            query_runs(client, p, "TRACE_ID", "INPUTS", "OUTPUTS", tools=True)
        )
    for run in roots:
        if run.reference_example_id:
            run_to_example[str(run.id)] = str(run.reference_example_id)
        if run.start_time and (
            latest_run_time is None or run.start_time > latest_run_time
        ):
            latest_run_time = run.start_time

    queries: set[str] = set()
    runs_by_id: dict[str, dict[str, Any]] = {}
    for run in tools:
        q = (run.inputs or {}).get("query")
        if isinstance(q, str) and q:
            queries.add(q)
        root_id = str(run.trace_id)
        example_id = run_to_example.get(root_id)
        if not example_id:
            continue
        outputs = run.outputs or {}
        text = outputs.get("output") or outputs.get("content") or ""
        if isinstance(text, str) and text:
            entry = runs_by_id.setdefault(
                root_id, {"example_id": example_id, "responses": []}
            )
            entry["responses"].append(text)

    return _ExperimentTraces(sorted(queries), runs_by_id, latest_run_time)


def _check_retrieval_from_traces(
    stopgaps: list[dict[str, Any]],
    runs_by_id: dict[str, dict[str, Any]],
    facts_by_example: dict[str, list[str]],
    log: logging.Logger,
) -> bool:
    """Log per-STOPGAP retrieval hit rates over repetitions, filtered to scenarios
    covering each statute.

    The sampling unit is the repetition (root run): a repetition counts as a hit
    if any of its tool responses contains the STOPGAP's verbatim target text. For
    each STOPGAP, the ORS number is extracted from its label and the denominator
    is restricted to repetitions of examples whose facts mention that statute.
    This is the L1/L2 layer check: did the right text land in retrieved passages
    during this experiment, for the runs that were supposed to retrieve it?

    Returns True if any STOPGAP had no relevant repetitions in the trace (a
    coverage gap), since the live re-query can still probe such a STOPGAP even
    when the datastore is unchanged.
    """
    n_examples = len({r["example_id"] for r in runs_by_id.values()})
    log.info(
        "L1/L2 trace check — %d repetition(s) across %d example(s):",
        len(runs_by_id),
        n_examples,
    )
    coverage_gap = False
    for sg in stopgaps:
        ors_match = re.search(r"\b(\d+\.\d+)", sg["label"])
        ors_num = ors_match.group(1) if ors_match else None

        if ors_num:
            relevant_eids = {
                eid
                for eid, facts in facts_by_example.items()
                if any(ors_num in fact for fact in facts)
            }
        else:
            relevant_eids = {r["example_id"] for r in runs_by_id.values()}

        relevant_runs = [
            r for r in runs_by_id.values() if r["example_id"] in relevant_eids
        ]
        if not relevant_runs:
            log.info("  [%s] no relevant scenarios found in experiment", sg["label"])
            coverage_gap = True
            continue

        hits = 0
        for r in relevant_runs:
            norm = [re.sub(r"\s+", " ", resp) for resp in r["responses"]]
            if _any_target_hit(sg["targets"], norm):
                hits += 1
        total_relevant = len(relevant_runs)

        if hits == total_relevant:
            status = "retirement candidate"
        elif hits == 0:
            status = "never retrieved"
        else:
            status = "partially retrieved"

        log.info(
            "  [%s] retrieved in %d/%d relevant repetition(s) — %s",
            sg["label"],
            hits,
            total_relevant,
            status,
        )

    return coverage_gap


def _datastore_last_update_time() -> datetime | None:
    """Return the laws datastore's last data-update time, or None if unavailable.

    Reads ``DataStore.billing_estimation`` from the Discovery Engine API, which
    records when the structured/unstructured data was last updated (i.e. the last
    reindex). Returns None on any failure so callers fall open.
    """
    try:
        from google.cloud import discoveryengine_v1beta as discoveryengine

        from tenantfirstaid.datastores import CorpusConfig, DatastoreKey
        from tenantfirstaid.google_auth import discoveryengine_client_options

        corpus = CorpusConfig.from_env()
        credentials = corpus.gcp.load_credentials()
        location = corpus.gcp.location
        client = discoveryengine.DataStoreServiceClient(
            credentials=credentials,
            client_options=discoveryengine_client_options(location),
        )
        datastore = corpus.require(DatastoreKey.LAWS)
        name = (
            f"projects/{corpus.gcp.project}"
            f"/locations/{location}"
            f"/collections/default_collection"
            f"/dataStores/{datastore}"
        )
        est = client.get_data_store(name=name).billing_estimation
        times = [
            t
            for t in (
                est.unstructured_data_update_time,
                est.structured_data_update_time,
            )
            if t
        ]
        return max(times) if times else None
    except Exception:
        return None


def _as_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC for safe comparison."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _datastore_unchanged_since_experiment(
    exp_time: datetime | None, log: logging.Logger
) -> bool:
    """Return True if the laws datastore has not been reindexed since the experiment ran.

    Compares the datastore's last data-update time against the experiment's latest
    root-run start time (passed in by the caller). Returns False when either
    timestamp is unavailable, so the caller falls open and runs the live re-query
    rather than skipping it on a guess.
    """
    ds_time = _datastore_last_update_time()
    if exp_time is None or ds_time is None:
        log.info(
            "Could not determine datastore vs. experiment timing; running the live "
            "re-query to be safe."
        )
        return False
    return _as_utc(ds_time) <= _as_utc(exp_time)


def cmd_run_list(args: argparse.Namespace) -> None:
    client = make_client()
    p: TracerSessionResult = read_project(client, args.experiment)
    headers = None if args.no_header else ("UUID", "NAME", "STATUS")
    _tabulate(
        [
            (str(run.id), run.name or "", (run.status or "").lower())
            for run in asyncio.run(query_runs(client, p, "NAME", "STATUS"))
        ],
        headers=headers,
    )


def cmd_run_exemplars(args: argparse.Namespace) -> None:
    """List runs for a specific scenario, sorted by evaluator score.

    Designed to replace the manual loop of:
      runs scores → runs show (to check scenario) → runs trace --project <name-or-uuid> --verbose.

    Prints one row per run in the target scenario, sorted from lowest to highest
    score for the chosen evaluator, so the worst and best exemplars are easy to
    pick for 'runs trace --project <name-or-uuid> --verbose'.
    """
    client = make_client()
    p: TracerSessionResult = read_project(client, args.experiment)
    runs: list[Run] = asyncio.run(
        query_runs(client, p, "REFERENCE_EXAMPLE_ID", "INPUTS")
    )
    if not runs:
        print("No runs found.")
        return

    run_ids = [run.id for run in runs]
    fb_by_run = _index_feedback_by_run(client, run_ids)

    example_ids = list(
        {str(run.reference_example_id) for run in runs if run.reference_example_id}
    )
    # Use -1 as sentinel so scenario_id=0 is not confused with "unknown".
    scenario_id_by_example = _index_scenario_ids(client, example_ids, default=-1)

    target = args.scenario_id
    scenario_runs = [
        run
        for run in runs
        if scenario_id_by_example.get(str(run.reference_example_id)) == target
    ]
    if not scenario_runs:
        print(f"No runs found for scenario_id={target}.")
        return

    evaluator_key: str = args.evaluator

    def _score(run: Any) -> float:
        for fb in fb_by_run.get(str(run.id), []):
            if fb.key == evaluator_key and fb.score is not None:
                return float(fb.score)
        return float("inf")  # Sort unevaluated runs after all scored runs.

    scores_by_run = {run.id: _score(run) for run in scenario_runs}
    scenario_runs.sort(key=lambda r: scores_by_run[r.id])

    rows: list[tuple[str, ...]] = []
    for run in scenario_runs:
        score = scores_by_run[run.id]
        score_str = f"{score:.2f}" if math.isfinite(score) else "N/A"
        query = str((run.inputs or {}).get("query", ""))
        rows.append(
            (score_str, str(run.id), query[:60] + ("…" if len(query) > 60 else ""))
        )

    headers = None if args.no_header else (evaluator_key, "RUN UUID", "QUERY")
    _tabulate(rows, headers=headers)


def cmd_run_show(args: argparse.Namespace) -> None:
    client = make_client()
    project_id: str = str(read_project(client, args.project).id)
    with asyncio.Runner() as runner:
        for run_id in args.run_id:
            run: Run = runner.run(
                client.runs.retrieve(
                    run_id,
                    project_id=project_id,
                    selects=["ID", "NAME", "STATUS", "INPUTS", "OUTPUTS", "ERROR"],
                )
            )
            print(
                json.dumps(
                    {
                        "id": str(run.id),
                        "name": run.name,
                        "status": run.status.lower() if run.status else None,
                        "inputs": run.inputs,
                        "outputs": run.outputs,
                        "error": run.error,
                    },
                    indent=2,
                )
            )


def cmd_run_feedback(args: argparse.Namespace) -> None:
    client = make_client()
    for fb in client.list_feedback(run_ids=[args.run_id]):
        print(
            json.dumps(
                {
                    "key": fb.key,
                    "score": fb.score,
                    "comment": fb.comment,
                },
                indent=2,
            )
        )


_TRACE_SNIP = 5000  # max chars shown per tool/llm content block before truncation


def cmd_run_trace(args: argparse.Namespace) -> None:
    client = make_client()
    project_id: str = str(read_project(client, args.project).id)
    verbose: bool = args.verbose
    fields: list[RunSelectField] = ["ID", "TRACE_ID", "NAME", "RUN_TYPE", "STATUS"]
    if verbose:
        fields.extend(["INPUTS", "OUTPUTS"])
    with asyncio.Runner() as runner:
        run: Run = runner.run(
            client.runs.retrieve(args.run_id, project_id=project_id, selects=fields)
        )
        if not run.trace_id:
            raise ValueError(f"Missing trace ID for run {args.run_id}")
        trace: TraceListRunsResponse = runner.run(
            client.traces.list_runs(
                run.trace_id, project_id=project_id, selects=[*fields, "PARENT_RUN_IDS"]
            )
        )

    # SmithDB returns a flat trace, including ancestors and siblings of a selected subrun.
    children: dict[str, list[Run]] = {}
    for item in trace.items or []:
        if item.parent_run_ids:
            children.setdefault(item.parent_run_ids[-1], []).append(item)

    def _snip(text: str) -> str:
        if len(text) > _TRACE_SNIP:
            return (
                text[:_TRACE_SNIP] + f"\n… [{len(text) - _TRACE_SNIP} chars truncated]"
            )
        return text

    def print_run(r: Run, depth: int = 0) -> None:
        indent = "  " * depth
        run_type: str = (r.run_type or "").lower()
        status: str = (r.status or "").lower()
        print(f"{indent}{r.name}  ({run_type})  status={status}")
        if verbose:
            if run_type == "tool":
                for k, v in (r.inputs or {}).items():
                    print(f"{indent}  in  {k}: {v!r}")
                raw = (r.outputs or {}).get("output", r.outputs)
                text = raw if isinstance(raw, str) else json.dumps(raw)
                print(f"{indent}  out {_snip(text)}")
            elif run_type == "llm":
                # Show the last message in the output (the model reply).
                generations = cast(
                    list[list[dict[str, Any]]],
                    (r.outputs or {}).get("generations", [[]]),
                )
                for gen_list in generations:
                    for gen in gen_list:
                        text = gen.get("text") or json.dumps(gen.get("message", {}))
                        print(f"{indent}  out {_snip(text)}")
        for child in children.get(r.id, []):
            print_run(child, depth + 1)

    print_run(run)


# ── evaluator subcommands ─────────────────────────────────────────────────────


def _prompt_columns() -> dict:
    """Return the registry of available columns for 'prompt list'.

    Each entry maps a column key to (header, extractor) where extractor is a
    callable that takes a Prompt object and returns a string.
    """

    def _date(p) -> str:
        dt = p.updated_at
        return dt.strftime("%Y-%m-%d %H:%M") if dt else ""

    return {
        "name": ("NAME", lambda p: str(p.repo_handle or "")),
        "date": ("LATEST COMMIT DATE", _date),
        "commit": ("LATEST COMMIT", lambda p: str(p.last_commit_hash or "")[:8]),
        "type": ("TYPE", lambda p: str(p.tags[0] if p.tags else "")),
        "commits": ("COMMITS", lambda p: str(p.num_commits or 0)),
    }


DEFAULT_PROMPT_COLUMNS = "name,date,commit,type"


def cmd_prompt_list(args: argparse.Namespace) -> None:
    col_registry = _prompt_columns()
    col_keys = [k.strip() for k in args.columns.split(",")]
    unknown = [k for k in col_keys if k not in col_registry]
    if unknown:
        valid = ", ".join(col_registry)
        print(
            f"error: unknown column(s): {', '.join(unknown)}. Valid: {valid}",
            file=sys.stderr,
        )
        sys.exit(1)

    client = make_client()
    # list_prompts yields ('repos', [Prompt, ...]) and ('total', int) tuples.
    all_prompts: list[Any] = []
    for key, val in client.list_prompts(is_public=False):
        if key == "repos":
            all_prompts.extend(val)
    if args.type:
        all_prompts = [p for p in all_prompts if args.type in (p.tags or [])]
    if not all_prompts:
        print("No prompts found.")
        return

    headers = None if args.no_header else tuple(col_registry[k][0] for k in col_keys)
    _tabulate(
        [tuple(col_registry[k][1](p) for k in col_keys) for p in all_prompts],
        headers=headers,
    )


def _extract_rubric(prompt_text: str) -> str:
    """Extract the rubric content from between <Rubric> tags in a full judge prompt."""
    match = re.search(r"<Rubric>\s*\n(.*?)\s*</Rubric>", prompt_text, re.DOTALL)
    if not match:
        raise ValueError("Could not find <Rubric>...</Rubric> tags in the prompt.")
    return match.group(1).strip() + "\n"


def cmd_prompt_pull(args: argparse.Namespace) -> None:
    """Pull rubric text from a Prompt Hub prompt back to a local file.

    The prompt must use <Rubric>…</Rubric> tags around the rubric text.
    Use 'prompt list' to find available prompt names.
    """
    local: Path = args.file

    if local.exists() and not args.force and not _git_is_clean(local):
        print(
            f"error: {local.name} has uncommitted changes. Commit first or pass --force.",
            file=sys.stderr,
        )
        sys.exit(1)

    client = make_client()
    pulled = client.pull_prompt(args.name)

    # pull_prompt returns different types depending on how the prompt was created.
    if isinstance(pulled, RunnableSequence):
        chat_prompt = pulled.first
        if not isinstance(chat_prompt, ChatPromptTemplate):
            print(
                f"error: first step of RunnableSequence for '{args.name}' is"
                f" '{type(chat_prompt).__name__}', expected ChatPromptTemplate.",
                file=sys.stderr,
            )
            sys.exit(1)
    elif isinstance(pulled, ChatPromptTemplate):
        chat_prompt = pulled
    else:
        print(
            f"error: unexpected prompt type '{type(pulled).__name__}' for '{args.name}'."
            " Cannot extract rubric.",
            file=sys.stderr,
        )
        sys.exit(1)

    first_msg = chat_prompt.messages[0]
    if not isinstance(first_msg, SystemMessagePromptTemplate):
        print(
            f"error: first message of '{args.name}' is '{type(first_msg).__name__}',"
            " expected SystemMessagePromptTemplate.",
            file=sys.stderr,
        )
        sys.exit(1)
    if not isinstance(first_msg.prompt, PromptTemplate):
        print(
            f"error: prompt template of '{args.name}' is '{type(first_msg.prompt).__name__}',"
            " expected PromptTemplate.",
            file=sys.stderr,
        )
        sys.exit(1)
    system_msg = first_msg.prompt.template
    rubric_text = _extract_rubric(system_msg)

    if args.dry_run:
        existing = local.read_text() if local.exists() else ""
        diff = list(
            difflib.unified_diff(
                existing.splitlines(keepends=True),
                rubric_text.splitlines(keepends=True),
                fromfile=f"a/{local.name}",
                tofile=f"b/{local.name}",
            )
        )
        if diff:
            print("".join(diff))
        else:
            print(f"{local.name}: no changes")
        return

    local.write_text(rubric_text)
    print(f"Pulled '{args.name}' → {local}")


def cmd_runs_stopgap_check(args: argparse.Namespace) -> None:
    """Check whether each system-prompt STOPGAP's verbatim text is retrievable.

    Two use cases:
      Retirement signal  — pass an experiment name; queries are pulled from its
                           tool runs (the real queries the agent issued).
      Regression check   — omit experiment, pass --query flags; useful after a
                           corpus reindex or datastore update.

    A STOPGAP is a retirement candidate when its hit rate reaches N/N at
    production params. Confirm by running a comparative eval without it.
    """
    logging.basicConfig(level=logging.INFO, format="%(levelname)s  %(message)s")
    log = logging.getLogger(__name__)

    from scripts.vertex_ai_search import search as vertex_search  # deferred: needs env
    from tenantfirstaid.location import UsaState

    prompt_path: Path = args.prompt
    stopgaps = _parse_stopgaps(prompt_path)

    if not stopgaps:
        print(f"No STOPGAPs found in {prompt_path}.", file=sys.stderr)
        sys.exit(1)

    log.info("Found %d STOPGAP(s) in %s", len(stopgaps), prompt_path.name)
    for sg in stopgaps:
        log.info("  %s  [%d target phrase(s)]", sg["label"], len(sg["targets"]))
        for t in sg["targets"]:
            snippet = t[:80] + ("..." if len(t) > 80 else "")
            log.info("    %r", snippet)

    _check_stopgaps_against_corpus(stopgaps, _CORPUS_DIR, log)

    if args.experiment:
        client = make_client()
        traces = _collect_experiment_traces(client, args.experiment)
        queries = traces.queries
        runs_by_id = traces.runs_by_id
        log.info(
            "Collected %d unique tool queries from %s", len(queries), args.experiment
        )
        coverage_gap = False
        if runs_by_id:
            example_ids = {r["example_id"] for r in runs_by_id.values()}
            facts_by_example: dict[str, list[str]] = {
                str(ex.id): list((ex.outputs or {}).get("facts") or [])
                for ex in client.list_examples(example_ids=list(example_ids))
            }
            coverage_gap = _check_retrieval_from_traces(
                stopgaps, runs_by_id, facts_by_example, log
            )
        # The live re-query only adds information when the datastore has changed
        # since the experiment (e.g. a reindex), or when the trace check left a
        # coverage gap it can probe directly. Otherwise it would just reproduce
        # the trace at the cost of live Vertex AI calls, so short-circuit.
        if (
            not args.force_requery
            and not coverage_gap
            and _datastore_unchanged_since_experiment(traces.latest_run_time, log)
        ):
            log.info(
                "Datastore unchanged since %s ran and the trace check covered every "
                "STOPGAP; skipping the live Vertex AI re-query (it would reproduce the "
                "trace). Reindex, omit the experiment and pass --query, or pass "
                "--force-requery to run it anyway.",
                args.experiment,
            )
            return
    else:
        queries = list(args.query or [])

    if not queries:
        print(
            "No queries to probe. Pass an experiment name or one or more --query flags.",
            file=sys.stderr,
        )
        sys.exit(1)

    max_results: int = args.max_results
    max_segments: int = args.max_segments
    state = UsaState("or")

    print(f"\nRetrieval params: {max_results} docs x {max_segments} segments\n")

    # Query Vertex once per unique query and cache the normalized segment texts.
    # The retrieved segments depend only on the query (and the fixed params), not
    # on the STOPGAP, so probing each STOPGAP separately would re-issue identical
    # paid searches — N STOPGAPs would multiply the call count N-fold.
    segments_by_query: dict[str, list[str]] = {}
    for q in queries:
        res = vertex_search(
            q,
            state=state,
            max_results=max_results,
            max_extractive_answer_count=1,
            max_extractive_segment_count=max_segments,
        )
        segments_by_query[q] = [
            re.sub(r"\s+", " ", seg.get("content") or "")
            for result in res.results
            for seg in (result.document.derived_struct_data or {}).get(
                "extractive_segments", []
            )
        ]

    for sg in stopgaps:
        hits = 0
        rows: list[tuple[str, str]] = []

        for q in queries:
            hit = _any_target_hit(sg["targets"], segments_by_query[q])
            hits += hit
            rows.append(("HIT " if hit else "miss", q[:72]))

        print(f"=== {sg['label']} ===")
        for status, q in rows:
            print(f"  [{status}] {q}")
        print(f"  -> STOPGAP text retrieved on {hits}/{len(queries)} queries\n")


# ── argument parser ────────────────────────────────────────────────────────────


def local_or_remote(value: str) -> str | Path:
    """argparse type for arguments that accept either a remote name or a local .jsonl path."""
    return Path(value) if value.endswith(".jsonl") else value


# ---------------------------------------------------------------------------
# history commands
# ---------------------------------------------------------------------------


def _require_entry(experiment: str) -> Path:
    path = find_entry(experiment)
    if path is None:
        print(f"No history entry found for experiment: {experiment}", file=sys.stderr)
        sys.exit(1)
    return path


def cmd_history_baseline(args: argparse.Namespace) -> None:  # noqa: ARG001
    """Print the best prior history entry to use as a regression baseline."""

    baseline = find_baseline()
    if baseline is None:
        print("No baseline found. Run an evaluation first.")
        return

    fm = parse_frontmatter(baseline)
    print(f"Baseline: {baseline}")
    print(f"  experiment:      {fm.get('experiment', '?')}")
    print(f"  timestamp:       {fm.get('timestamp', '?')}")
    print(f"  git_commit:      {fm.get('git_commit', '?')}")
    print(f"  git_branch:      {fm.get('git_branch', '?')}")
    print(f"  git_dirty:       {fm.get('git_dirty', '?')}")
    print(f"  dataset:         {fm.get('dataset', '?')}")
    print(f"  dataset_version: {fm.get('dataset_version', '?')}")

    entries = sorted(HISTORY_DIR.glob("*.md"), reverse=True)
    print(f"\nAll history entries ({len(entries)} total):")
    for e in entries:
        tag = " ← baseline" if e == baseline else ""
        efm = parse_frontmatter(e)
        print(
            f"  {e.name}  "
            f"[{efm.get('git_branch', '?')}  dirty={efm.get('git_dirty', '?')}]{tag}"
        )


def cmd_history_find(args: argparse.Namespace) -> None:
    """Print the path of the history entry for a specific experiment."""
    print(_require_entry(args.experiment))


def cmd_history_append(args: argparse.Namespace) -> None:
    """Append triage or hypotheses content to a history entry."""
    path = _require_entry(args.experiment)
    section = args.section.capitalize()
    append_section(path, section, args.content)
    print(f"Updated {section} in {path}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    nouns = parser.add_subparsers(dest="noun", metavar="COMMAND")
    nouns.required = True

    # ── dataset ──────────────────────────────────────────────────────────────
    ds_parser = nouns.add_parser("dataset", help="Manage datasets.")
    ds_sub = ds_parser.add_subparsers(dest="verb", metavar="SUBCOMMAND")
    ds_sub.required = True

    p = ds_sub.add_parser("list", help="List datasets.")
    p.add_argument("--no-header", action="store_true", help="Suppress column headers.")
    p.set_defaults(func=cmd_dataset_list)

    p = ds_sub.add_parser("create", help="Create a new empty dataset.")
    p.add_argument(
        "name",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.set_defaults(func=cmd_dataset_create)

    p = ds_sub.add_parser("delete", help="Delete a dataset.")
    p.add_argument(
        "name",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.set_defaults(func=cmd_dataset_delete)

    p = ds_sub.add_parser("push", help="Upload a local JSONL file to a dataset.")
    p.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=DEFAULT_JSONL,
        metavar="file.jsonl",
        help=f"Local JSONL file to upload (default: {DEFAULT_JSONL.name})",
    )
    p.add_argument(
        "remote",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.set_defaults(func=cmd_dataset_push)

    p = ds_sub.add_parser("pull", help="Download a dataset to a local JSONL file.")
    p.add_argument(
        "remote",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=DEFAULT_JSONL,
        metavar="file.jsonl",
        help=f"Local file to write (default: {DEFAULT_JSONL.name})",
    )
    p.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Overwrite local file even if it has uncommitted changes.",
    )
    p.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Show what would be pulled without writing the file.",
    )
    p.set_defaults(func=cmd_dataset_pull)

    p = ds_sub.add_parser("diff", help="Diff two datasets by scenario_id.")
    p.add_argument(
        "left",
        type=local_or_remote,
        metavar="name|file.jsonl",
        help="Left side: dataset name or local JSONL file.",
    )
    p.add_argument(
        "right",
        type=local_or_remote,
        metavar="name|file.jsonl",
        help="Right side: dataset name or local JSONL file.",
    )
    p.set_defaults(func=cmd_dataset_diff)

    p = ds_sub.add_parser("merge", help="Copy new examples from source into target.")
    p.add_argument(
        "source",
        type=local_or_remote,
        metavar="name|file.jsonl",
        help="Source dataset name or local JSONL file to copy from.",
    )
    p.add_argument(
        "target",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"Target LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.set_defaults(func=cmd_dataset_merge)

    p = ds_sub.add_parser(
        "validate", help="Validate a local JSONL file against the schema."
    )
    p.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=DEFAULT_JSONL,
        metavar="file.jsonl",
        help=f"Local JSONL file to validate (default: {DEFAULT_JSONL.name})",
    )
    p.add_argument(
        "--schema",
        type=Path,
        default=DEFAULT_SCHEMA,
        help="JSON Schema file (default: %(default)s)",
    )
    p.set_defaults(func=cmd_dataset_validate)

    # ── example ──────────────────────────────────────────────────────────────
    example_parser = nouns.add_parser(
        "example", help="Manage examples within a dataset."
    )
    example_sub = example_parser.add_subparsers(dest="verb", metavar="SUBCOMMAND")
    example_sub.required = True

    p = example_sub.add_parser("list", help="List examples in a dataset.")
    p.add_argument(
        "dataset",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.add_argument("--no-header", action="store_true", help="Suppress column headers.")
    p.set_defaults(func=cmd_example_list)

    p = example_sub.add_parser("show", help="Print a single example.")
    p.add_argument(
        "dataset",
        type=local_or_remote,
        nargs="?",
        default=DEFAULT_JSONL,
        metavar="name|file.jsonl",
        help=f"Dataset name or local JSONL file (default: {DEFAULT_JSONL.name})",
    )
    p.add_argument("scenario_id", type=int, help="scenario_id from metadata.")
    p.set_defaults(func=cmd_example_show)

    p = example_sub.add_parser(
        "append", help="Append examples from a JSONL file to a dataset."
    )
    p.add_argument(
        "dataset",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=DEFAULT_JSONL,
        metavar="file.jsonl",
        help=f"Local JSONL file containing examples to append (default: {DEFAULT_JSONL.name})",
    )
    p.set_defaults(func=cmd_example_append)

    p = example_sub.add_parser("remove", help="Remove an example by scenario_id.")
    p.add_argument(
        "dataset",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.add_argument("scenario_id", type=int, help="scenario_id from metadata.")
    p.set_defaults(func=cmd_example_remove)

    p = example_sub.add_parser(
        "adopt",
        help="Assign scenario_ids to remote examples created in the LangSmith UI.",
        description=(
            "Assign a scenario_id, and the city/state/tags/dataset_split metadata that "
            "goes with it, to every remote example that lacks one. IDs are handed out "
            "in creation order starting one past the highest currently in use. Only "
            "metadata is written: inputs and outputs are left untouched, and content "
            "worth a human look is reported as a warning. Follow with 'dataset pull' "
            "to bring the labeled examples into the local JSONL file."
        ),
    )
    p.add_argument(
        "dataset",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.add_argument(
        "--start-id",
        type=int,
        default=None,
        metavar="N",
        help="First scenario_id to assign (default: one past the highest in use).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the assignments without writing them to LangSmith.",
    )
    p.set_defaults(func=cmd_example_adopt)

    p = example_sub.add_parser("update", help="Update an example from a JSONL file.")
    p.add_argument(
        "dataset",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.add_argument("scenario_id", type=int, help="scenario_id from metadata.")
    p.add_argument(
        "file",
        type=Path,
        nargs="?",
        default=DEFAULT_JSONL,
        metavar="file.jsonl",
        help=f"Local JSONL file to read the updated example from (default: {DEFAULT_JSONL.name})",
    )
    p.set_defaults(func=cmd_example_update)

    # ── experiment ───────────────────────────────────────────────────────────
    ex_parser = nouns.add_parser("experiment", help="Inspect experiments.")
    ex_sub = ex_parser.add_subparsers(dest="verb", metavar="SUBCOMMAND")
    ex_sub.required = True

    p = ex_sub.add_parser("list", help="List experiments run against a dataset.")
    p.add_argument(
        "dataset",
        nargs="?",
        default=DEFAULT_DATASET_NAME,
        metavar="name",
        help=f"LangSmith dataset name (default: {DEFAULT_DATASET_NAME})",
    )
    p.add_argument("--no-header", action="store_true", help="Suppress column headers.")
    p.set_defaults(func=cmd_experiment_list)

    p = ex_sub.add_parser(
        "show",
        help="Print run count and mean/stdev per evaluator for an experiment.",
        description=(
            "Print a JSON summary of an experiment: run count, start/end time, "
            "and mean/stdev for each evaluator key. "
            "Scores are aggregated directly from stored runs and feedback rather "
            "than the cached project metadata, which is not always populated."
        ),
    )
    p.add_argument(
        "experiment", metavar="name-or-uuid", help="LangSmith experiment name or UUID."
    )
    p.set_defaults(func=cmd_experiment_show)

    p = ex_sub.add_parser(
        "compare",
        help="Compare two experiments side-by-side: run count and mean (with σ) per evaluator.",
        description=(
            "Print a side-by-side table of run count and mean with standard deviation per evaluator "
            "for two experiments run against the same dataset. "
            "Useful for measuring the effect of a prompt or model change."
        ),
    )
    p.add_argument(
        "experiment1", metavar="name-or-uuid", help="First experiment name or UUID."
    )
    p.add_argument(
        "experiment2", metavar="name-or-uuid", help="Second experiment name or UUID."
    )
    p.set_defaults(func=cmd_experiment_compare)

    p = ex_sub.add_parser(
        "results",
        help="Print per-run inputs, outputs, and evaluator scores as JSONL.",
        description=(
            "Stream one JSON object per run to stdout: inputs, model outputs, "
            "and evaluator feedback scores. The feedback object maps evaluator keys "
            "to SmithDB feedback stats (for example, avg and comments). "
            "Useful for inspecting individual results or piping to jq / other tools."
        ),
    )
    p.add_argument(
        "experiment", metavar="name-or-uuid", help="LangSmith experiment name or UUID."
    )
    p.set_defaults(func=cmd_experiment_results)

    p = ex_sub.add_parser(
        "markdown",
        help="Export root-run conversations to a human-readable markdown file.",
        description=(
            "Render every root run of an experiment or tracing project as a "
            "human-readable User/Assistant transcript, with each run's city and "
            "state. Internal tool (RAG retrieval) and system messages are dropped. "
            "Useful for reviewing production traces before turning them into "
            "evaluation examples."
        ),
    )
    p.add_argument(
        "experiment",
        metavar="name-or-uuid",
        help="LangSmith experiment or tracing project name or UUID.",
    )
    p.add_argument(
        "file", type=Path, metavar="file.md", help="Local markdown file to write."
    )
    p.add_argument(
        "--days",
        type=int,
        default=RETENTION_DAYS,
        metavar="N",
        help=(
            f"Only include runs from the last N days (default: {RETENTION_DAYS}, the LangSmith "
            "default retention window). Shrink for a more recent slice; values "
            f"above {RETENTION_DAYS} are clamped since older traces are already purged."
        ),
    )
    p.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Overwrite local file even if it has uncommitted changes.",
    )
    p.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Show what would be written without writing the file.",
    )
    p.set_defaults(func=cmd_experiment_markdown)

    p = ex_sub.add_parser(
        "stats",
        help=(
            "Print per-evaluator consistency tables: one row per scenario showing "
            "mean, stdev, and score frequency (0.0 / 0.5 / 1.0) across repetitions. "
            "Followed by a scenario key mapping S1, S2, ... to full example queries."
        ),
        description=(
            "Print per-evaluator consistency tables for an experiment. "
            "Each table has one row per scenario showing mean, stdev, and the count "
            "of runs that scored 0.0, 0.5, or 1.0. "
            "Non-standard scores (if any) appear in separate columns to the right. "
            "A scenario key at the end maps S1, S2, ... to the full example query "
            "and repetition count. "
            "Use --evaluator to restrict output to specific evaluators."
        ),
    )
    p.add_argument(
        "experiment", metavar="name-or-uuid", help="LangSmith experiment name or UUID."
    )
    p.add_argument(
        "--evaluator",
        metavar="name",
        action="append",
        help=(
            "Show only this evaluator. Repeatable: "
            "--evaluator 'legal correctness' --evaluator tone."
        ),
    )
    p.set_defaults(func=cmd_experiment_stats)

    # ── runs ──────────────────────────────────────────────────────────────────
    runs_parser = nouns.add_parser("runs", help="Inspect individual runs.")
    runs_sub = runs_parser.add_subparsers(dest="verb", metavar="SUBCOMMAND")
    runs_sub.required = True

    p = runs_sub.add_parser("list", help="List runs in an experiment.")
    p.add_argument(
        "experiment", metavar="name-or-uuid", help="LangSmith experiment name or UUID."
    )
    p.add_argument("--no-header", action="store_true", help="Suppress column headers.")
    p.set_defaults(func=cmd_run_list)

    p = runs_sub.add_parser(
        "exemplars",
        help=(
            "List runs for a specific scenario sorted by evaluator score — "
            "worst to best — so you can pick UUIDs for 'runs trace --project <name-or-uuid> --verbose'."
        ),
    )
    p.add_argument(
        "experiment", metavar="name-or-uuid", help="LangSmith experiment name or UUID."
    )
    p.add_argument(
        "scenario_id",
        type=int,
        metavar="scenario-id",
        help="scenario_id from 'experiment stats' (the number in brackets, e.g. 3 for [3]).",
    )
    p.add_argument(
        "--evaluator",
        metavar="key",
        required=True,
        help="Evaluator key to sort by (e.g. 'legal correctness').",
    )
    p.add_argument("--no-header", action="store_true", help="Suppress column headers.")
    p.set_defaults(func=cmd_run_exemplars)

    p = runs_sub.add_parser(
        "show", help="Print inputs, outputs, and status for one or more runs."
    )
    p.add_argument("run_id", nargs="+", help="One or more LangSmith run UUIDs.")
    p.add_argument(
        "--project",
        required=True,
        metavar="name-or-uuid",
        help="LangSmith project or experiment owning the run(s).",
    )
    p.set_defaults(func=cmd_run_show)

    p = runs_sub.add_parser("feedback", help="Print evaluator scores for a run.")
    p.add_argument("run_id", help="LangSmith run UUID.")
    p.set_defaults(func=cmd_run_feedback)

    p = runs_sub.add_parser("trace", help="Print the full call tree for a run.")
    p.add_argument("run_id", help="LangSmith run UUID.")
    p.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Include tool call arguments, tool responses, and LLM output at each node.",
    )
    p.add_argument(
        "--project",
        required=True,
        metavar="name-or-uuid",
        help="LangSmith project or experiment owning the run(s).",
    )
    p.set_defaults(func=cmd_run_trace)

    p = runs_sub.add_parser(
        "stopgap-check",
        help=(
            "Check whether each system-prompt STOPGAP's verbatim text is retrievable "
            "at production params."
        ),
        description=(
            "Parses STOPGAP entries from system_prompt.md, logs each one found at INFO "
            "level, then probes Vertex AI Search to report hit rate per STOPGAP.\n\n"
            "Two use cases:\n"
            "  Retirement signal  — pass an experiment name; queries come from its tool "
            "runs.\n"
            "                       A STOPGAP whose hit rate reaches N/N is a retirement "
            "candidate.\n"
            "  Regression check   — omit experiment, pass --query flags; verify specific "
            "queries\n"
            "                       still hit after a corpus reindex or datastore update."
        ),
    )
    p.add_argument(
        "experiment",
        nargs="?",
        metavar="name-or-uuid",
        help=(
            "LangSmith experiment to pull production queries from. "
            "Omit to use --query instead."
        ),
    )
    p.add_argument(
        "--query",
        action="append",
        metavar="text",
        help="Ad-hoc query to probe (repeatable). Used when no experiment is given.",
    )
    p.add_argument(
        "--prompt",
        type=Path,
        default=_SYSTEM_PROMPT_PATH,
        metavar="path",
        help="Path to system_prompt.md (default: %(default)s).",
    )
    p.add_argument(
        "--max-results",
        type=int,
        default=3,
        metavar="N",
        help="Documents per query (default: %(default)s — matches production).",
    )
    p.add_argument(
        "--max-segments",
        type=int,
        default=3,
        metavar="N",
        help="Extractive segments per document (default: %(default)s — matches production).",
    )
    p.add_argument(
        "--force-requery",
        action="store_true",
        help=(
            "Run the live Vertex AI re-query even when the datastore is unchanged "
            "since the experiment ran (by default it is skipped as redundant)."
        ),
    )
    p.set_defaults(func=cmd_runs_stopgap_check)

    # ── prompt ───────────────────────────────────────────────────────────────
    pr_parser = nouns.add_parser(
        "prompt", help="Manage Prompt Hub prompts used by bound evaluators."
    )
    pr_sub = pr_parser.add_subparsers(dest="verb", metavar="SUBCOMMAND")
    pr_sub.required = True

    p = pr_sub.add_parser("list", help="List prompts in the Prompt Hub.")
    p.add_argument("--no-header", action="store_true", help="Suppress column headers.")
    p.add_argument(
        "--type",
        metavar="type",
        default=None,
        help="Filter by prompt type (e.g. StructuredPrompt, ChatPromptTemplate).",
    )
    p.add_argument(
        "--columns",
        metavar="cols",
        default=DEFAULT_PROMPT_COLUMNS,
        help=f"Comma-separated columns to show (default: {DEFAULT_PROMPT_COLUMNS})."
        " Available: name, date, commit, type, commits.",
    )
    p.set_defaults(func=cmd_prompt_list)

    p = pr_sub.add_parser(
        "pull",
        help="Pull rubric text from a Prompt Hub prompt to a local file.",
    )
    p.add_argument(
        "name", metavar="hub-name", help="Prompt Hub prompt name (from 'prompt list')."
    )
    p.add_argument("file", type=Path, metavar="file", help="Local file to write.")
    p.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Overwrite local file even if it has uncommitted changes.",
    )
    p.add_argument(
        "--dry-run",
        "-n",
        action="store_true",
        help="Show a diff of what would change without writing the file.",
    )
    p.set_defaults(func=cmd_prompt_pull)

    hist_parser = nouns.add_parser("history", help="Manage local eval run history.")
    hist_sub = hist_parser.add_subparsers(dest="verb", metavar="SUBCOMMAND")
    hist_sub.required = True

    p = hist_sub.add_parser(
        "baseline",
        help="Print the best prior history entry to use as a regression baseline.",
    )
    p.set_defaults(func=cmd_history_baseline)

    p = hist_sub.add_parser(
        "find",
        help="Print the path of the history entry for a specific experiment.",
    )
    p.add_argument("experiment", help="Experiment name or unique fragment.")
    p.set_defaults(func=cmd_history_find)

    p = hist_sub.add_parser(
        "append",
        help="Append triage or hypotheses content to a history entry.",
    )
    p.add_argument("experiment", help="Experiment name or unique fragment.")
    p.add_argument(
        "--section",
        choices=["triage", "hypotheses"],
        required=True,
        help="Section to update.",
    )
    p.add_argument("--content", required=True, help="Markdown content to write.")
    p.set_defaults(func=cmd_history_append)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
