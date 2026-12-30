"""Check that the law search index matches the repo's law files before a run.

The chatbot answers from the Vertex AI Search datastore that
VERTEX_AI_DATASTORE_LAWS names, not from the files in this repo. A `.env` that
still names a retired datastore therefore gives answers based on old law, and
nothing else in a run would show it.

The check only reads. It compares checksums, so it does not download the files.
"""

import base64
import hashlib
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from google.api_core.exceptions import GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.cloud import discoveryengine_v1 as discoveryengine
from google.cloud import storage

from scripts.generate_metadata_jsonl import DOCUMENTS_DIR, infer_city
from tenantfirstaid.datastores import DATASTORE_PREFIX, CorpusConfig, DatastoreKey
from tenantfirstaid.google_auth import discoveryengine_client_options

LAWS_VARIABLE = f"{DATASTORE_PREFIX}{DatastoreKey.LAWS.upper()}"

# This pinned issue lists every datastore and which ones are deployed.
DATASTORE_ISSUE = "https://github.com/codeforpdx/tenantfirstaid/issues/276"


@dataclass(frozen=True)
class LawFile:
    """What has to be the same for the chatbot to find the same law."""

    # This is a base64 MD5 digest, which is the form Cloud Storage reports. It
    # is None when the index does not hold the file's current content.
    md5: str | None
    # The chatbot filters its searches by city. "null" marks a state law.
    city: str


# File names are unique in the repo, but an index could hold two files with the
# same name, so each name maps to every version found.
type LawFiles = Mapping[str, frozenset[LawFile]]


@dataclass(frozen=True)
class LawIndexMismatch:
    """How a law index differs from the repo's law files, by file name."""

    changed: tuple[str, ...] = ()
    only_in_repo: tuple[str, ...] = ()
    only_in_index: tuple[str, ...] = ()

    def summary(self) -> str:
        """Return one line that names only the kinds of difference present."""
        kinds = {
            "changed": self.changed,
            "only in repo": self.only_in_repo,
            "only in index": self.only_in_index,
        }
        return "; ".join(
            f"{kind}: {', '.join(names)}" for kind, names in kinds.items() if names
        )


class LawIndexMismatchError(Exception):
    """Raised when the law index differs from the repo, or cannot be read."""


class LawIndexUnreadableError(Exception):
    """Raised when the law index or its source files cannot be read."""


def _group(files: Iterable[tuple[str, LawFile]]) -> LawFiles:
    grouped: defaultdict[str, set[LawFile]] = defaultdict(set)
    for name, file in files:
        grouped[name].add(file)
    return {name: frozenset(versions) for name, versions in grouped.items()}


def compare_law_files(*, repo: LawFiles, index: LawFiles) -> LawIndexMismatch | None:
    """Return how the two sets of files differ, or None when they match."""
    mismatch = LawIndexMismatch(
        changed=tuple(
            sorted(
                name for name in repo.keys() & index.keys() if repo[name] != index[name]
            )
        ),
        only_in_repo=tuple(sorted(repo.keys() - index.keys())),
        only_in_index=tuple(sorted(index.keys() - repo.keys())),
    )
    return None if mismatch == LawIndexMismatch() else mismatch


def read_repo_law_files(documents_dir: Path = DOCUMENTS_DIR) -> LawFiles:
    """Return the law files in the repo."""
    return _group(
        (
            path.name,
            LawFile(
                md5=base64.b64encode(hashlib.md5(path.read_bytes()).digest()).decode(),
                city=infer_city(path.relative_to(documents_dir)) or "null",
            ),
        )
        for path in documents_dir.rglob("*.txt")
    )


def _read_indexed_file(
    document: discoveryengine.Document, bucket_client: storage.Client
) -> tuple[str, LawFile]:
    uri = document.content.uri
    bucket_name, _, blob_name = uri.removeprefix("gs://").partition("/")
    blob = bucket_client.bucket(bucket_name).get_blob(blob_name)
    # The index keeps its own copy of the text. If the source file was deleted
    # or replaced after indexing, its checksum says nothing about that copy.
    is_current = (
        blob is not None
        and blob.updated is not None
        and document.index_time is not None
        and blob.updated <= document.index_time
    )
    return PurePosixPath(blob_name).name, LawFile(
        md5=blob.md5_hash if blob is not None and is_current else None,
        city=dict(document.struct_data or {}).get("city", "null"),
    )


def read_indexed_law_files(corpus: CorpusConfig) -> LawFiles:
    """Return the files that the configured law index was built from.

    Raises:
        LawIndexUnreadableError: The index or its source files cannot be read.
    """
    gcp = corpus.gcp
    datastore = corpus.require(DatastoreKey.LAWS)
    branch = (
        f"projects/{gcp.project}/locations/{gcp.location}"
        f"/collections/default_collection/dataStores/{datastore}"
        "/branches/default_branch"
    )
    try:
        credentials = gcp.load_credentials()
        documents = discoveryengine.DocumentServiceClient(
            credentials=credentials,
            client_options=discoveryengine_client_options(gcp.location),
        ).list_documents(parent=branch)
        bucket_client = storage.Client(project=gcp.project, credentials=credentials)
        return _group(
            _read_indexed_file(document, bucket_client) for document in documents
        )
    except (GoogleAPIError, GoogleAuthError) as exc:
        raise LawIndexUnreadableError(str(exc)) from exc


def describe_law_mismatch(mismatch: LawIndexMismatch, datastore: str) -> str:
    """Return a message that lists the differences and how to fix them."""
    return "\n".join(
        [
            f"The law index '{datastore}' differs from the law files in this repo:",
            f"  {mismatch.summary()}",
            "",
            "The chatbot would answer from the index, so the scores would describe",
            "different law from the version in this repo.",
            "",
            f"Most likely {LAWS_VARIABLE} in backend/.env names an old index.",
            "The one in production is listed in the newest table in this issue:",
            f"  {DATASTORE_ISSUE}",
            "",
            "If you changed the law files, build a new index from them first. See",
            "backend/developer_guide/07-corpus-ingestion.qmd.",
            "",
            "To run anyway, pass --allow-law-index-mismatch.",
        ]
    )


def check_law_index(*, allow_mismatch: bool) -> str:
    """Return the "Law index matches repo" value to record for this run.

    Raises:
        LawIndexMismatchError: The index differs from the repo or cannot be read,
            and allow_mismatch is False
    """
    corpus = CorpusConfig.from_env()
    datastore = corpus.require(DatastoreKey.LAWS)
    try:
        mismatch = compare_law_files(
            repo=read_repo_law_files(), index=read_indexed_law_files(corpus)
        )
    except LawIndexUnreadableError as exc:
        message = (
            f"The law index '{datastore}' could not be compared with the law files "
            f"in this repo:\n  {exc}\n\n"
            "To run anyway, pass --allow-law-index-mismatch."
        )
        result = "not checked (could not read the index)"
    else:
        if mismatch is None:
            return "yes"
        message = describe_law_mismatch(mismatch, datastore)
        result = f"no ({mismatch.summary()})"
    if not allow_mismatch:
        raise LawIndexMismatchError(message)
    print(f"warning: {message}", file=sys.stderr)
    return result
