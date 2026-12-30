"""Query the Vertex AI Search datastore directly, bypassing LangChain/LangGraph.

Useful for debugging retrieval quality independently of the agent framework:
what passages does the datastore actually return for a given query and filter?

Usage:
    uv run python -m scripts.vertex_ai_search search "security deposit interest" --state or
    uv run python -m scripts.vertex_ai_search search "ORS 90.155 notice delivery" --state or --city portland
    uv run python -m scripts.vertex_ai_search search "nonpayment notice timing" --state or --max-results 10
    uv run python -m scripts.vertex_ai_search search "ORS 90.427" --state or --raw

    # Sweep extraction params to find diminishing returns:
    uv run python -m scripts.vertex_ai_search shmoo \\
        "72 hour nonpayment notice week-to-week ORS 90.394" \\
        --target "fifth day" --state or
"""

import argparse
import json
import textwrap
from dataclasses import dataclass, field
from typing import Literal

from google.cloud import discoveryengine_v1beta as discoveryengine

lazy from tenantfirstaid.datastores import CorpusConfig, DatastoreKey
lazy from tenantfirstaid.google_auth import (
    discoveryengine_client_options,
)
lazy from tenantfirstaid.langchain_tools import filter_builder, repair_mojibake
lazy from tenantfirstaid.location import OregonCity, UsaState

SearchResult = discoveryengine.SearchResponse.SearchResult
SpellMode = discoveryengine.SearchRequest.SpellCorrectionSpec.Mode


@dataclass
class Passage:
    doc_id: str
    type: Literal["answer", "segment"]
    content: str


@dataclass
class SearchResults:
    corrected_query: str
    results: list[SearchResult] = field(default_factory=list)

    def passages(self) -> list[Passage]:
        """Collect all extractive answers and segments from this response."""
        out: list[Passage] = []
        for result in self.results:
            doc = result.document
            struct = doc.derived_struct_data
            if not struct:
                continue
            doc_id = doc.id or "(no id)"
            for answer in struct.get("extractive_answers", []):
                content = repair_mojibake(answer.get("content", ""))
                out.append(Passage(doc_id=doc_id, type="answer", content=content))
            for segment in struct.get("extractive_segments", []):
                content = repair_mojibake(segment.get("content", ""))
                out.append(Passage(doc_id=doc_id, type="segment", content=content))
        return out

    def display(self, *, raw: bool = False, width: int = 100) -> None:
        """Pretty-print these search results to stdout."""
        if self.corrected_query:
            print(f"Spell-corrected query: {self.corrected_query}\n")

        for i, result in enumerate(self.results, 1):
            doc = result.document
            struct = doc.derived_struct_data

            doc_id = doc.id or "(no id)"
            title = struct.get("title", "(no title)") if struct else "(no struct_data)"

            print(f"── Result {i}: {title} ──")
            print(f"  doc_id: {doc_id}")

            if struct:
                link = struct.get("link", "")
                if link:
                    print(f"  link:   {link}")

                self._print_passages(
                    "extractive_answer",
                    struct.get("extractive_answers", []),
                    width=width,
                )
                self._print_passages(
                    "extractive_segment",
                    struct.get("extractive_segments", []),
                    width=width,
                )

                for j, snippet in enumerate(struct.get("snippets", [])):
                    text = repair_mojibake(snippet.get("snippet", ""))
                    print(f"  snippet[{j}]:")
                    print(self._wrap(text, width=width))

            if raw:
                print("  raw_struct_data:")
                print(
                    textwrap.indent(
                        json.dumps(
                            dict(struct) if struct else {},
                            indent=2,
                            default=str,
                        ),
                        "    ",
                    )
                )

            print()

        if not self.results:
            print("No results found.")
        else:
            print(f"({len(self.results)} results)")

    @staticmethod
    def _print_passages(key: str, items: list, *, width: int) -> None:
        for j, item in enumerate(items):
            content = repair_mojibake(item.get("content", ""))
            page = item.get("pageNumber", "?")
            print(f"  {key}[{j}] (page {page}):")
            print(SearchResults._wrap(content, width=width))

    @staticmethod
    def _wrap(text: str, *, width: int) -> str:
        return textwrap.fill(
            text,
            width=width,
            initial_indent="    ",
            subsequent_indent="    ",
        )


def search(
    query: str,
    *,
    state: UsaState,
    city: OregonCity | None = None,
    max_results: int = 5,
    max_extractive_answer_count: int = 5,
    max_extractive_segment_count: int = 3,
    spell_correction: SpellMode = SpellMode.AUTO,
    datastore_override: str | None = None,
    corpus: CorpusConfig | None = None,
) -> SearchResults:
    """Run a search against the Vertex AI Search datastore and return results.

    Pass ``corpus`` to reuse an already-resolved configuration. A sweep calls this
    in a loop, and re-reading the environment on each iteration would let a value
    change part-way through one run.
    """
    corpus = corpus if corpus is not None else CorpusConfig.from_env()
    credentials = corpus.gcp.load_credentials()

    location = corpus.gcp.location
    client = discoveryengine.SearchServiceClient(
        credentials=credentials,
        client_options=discoveryengine_client_options(location),
    )

    datastore = datastore_override or corpus.require(DatastoreKey.LAWS)
    serving_config = (
        f"projects/{corpus.gcp.project}"
        f"/locations/{location}"
        f"/collections/default_collection"
        f"/dataStores/{datastore}"
        f"/servingConfigs/default_serving_config"
    )

    content_search_spec = discoveryengine.SearchRequest.ContentSearchSpec(
        extractive_content_spec=discoveryengine.SearchRequest.ContentSearchSpec.ExtractiveContentSpec(
            max_extractive_answer_count=max_extractive_answer_count,
            max_extractive_segment_count=max_extractive_segment_count,
        ),
        snippet_spec=discoveryengine.SearchRequest.ContentSearchSpec.SnippetSpec(
            return_snippet=True,
        ),
    )

    spell_correction_spec = discoveryengine.SearchRequest.SpellCorrectionSpec(
        mode=spell_correction,
    )

    request = discoveryengine.SearchRequest(
        serving_config=serving_config,
        query=query,
        page_size=max_results,
        filter=filter_builder(state, city),
        content_search_spec=content_search_spec,
        spell_correction_spec=spell_correction_spec,
    )

    pager = client.search(request)
    return SearchResults(
        corrected_query=pager.corrected_query,
        results=list(pager),
    )


def _shmoo(
    query: str,
    *,
    state: UsaState,
    city: OregonCity | None = None,
    max_results: int = 5,
    targets: list[str],
    max_answer_sweep: int = 5,
    max_segment_sweep: int = 10,
    datastore: str,
    corpus: CorpusConfig,
) -> None:
    """Sweep extractive answer and segment counts, reporting where targets appear."""
    targets_lower = [t.lower() for t in targets]

    def _check(passages: list[Passage]) -> list[str]:
        """Return deduplicated list of strings of the form "doc_id:type" where any target matched."""
        seen: set[str] = set()
        hits = []
        for p in passages:
            key = f"{p.doc_id}:{p.type}"
            content_lower = p.content.lower()
            if key not in seen and any(t in content_lower for t in targets_lower):
                seen.add(key)
                hits.append(key)
        return hits

    print(f"Query:     {query}")
    print(f"Filter:    {filter_builder(state, city)}")
    print(f"Datastore: {datastore}")
    print(f"Targets:   {targets}")
    print(f"Docs:      {max_results}")
    print()

    # Each axis is swept independently with the other fixed at 1, avoiding O(m×n)
    # API calls. The independent maxima are sufficient for tuning each parameter.

    # Sweep extractive answers (segments fixed at 1).
    print(f"{'answers':>8}  {'hits':>4}  where")
    print(f"{'-------':>8}  {'----':>4}  -----")
    prev_hit_count = 0
    for n in range(1, max_answer_sweep + 1):
        response = search(
            query,
            state=state,
            city=city,
            max_results=max_results,
            max_extractive_answer_count=n,
            max_extractive_segment_count=1,
            datastore_override=datastore,
            corpus=corpus,
        )
        passages = response.passages()
        hits = _check(passages)
        marker = "  <-- new" if len(hits) > prev_hit_count else ""
        locations = ", ".join(hits) if hits else "(none)"
        print(f"{n:>8}  {len(hits):>4}  {locations}{marker}")
        prev_hit_count = len(hits)

    print()

    # Sweep extractive segments (answers fixed at 1).
    print(f"{'segments':>8}  {'hits':>4}  where")
    print(f"{'--------':>8}  {'----':>4}  -----")
    prev_hit_count = 0
    for n in range(1, max_segment_sweep + 1):
        response = search(
            query,
            state=state,
            city=city,
            max_results=max_results,
            max_extractive_answer_count=1,
            max_extractive_segment_count=n,
            datastore_override=datastore,
            corpus=corpus,
        )
        passages = response.passages()
        hits = _check(passages)
        marker = "  <-- new" if len(hits) > prev_hit_count else ""
        locations = ", ".join(hits) if hits else "(none)"
        print(f"{n:>8}  {len(hits):>4}  {locations}{marker}")
        prev_hit_count = len(hits)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Query Vertex AI Search directly, bypassing LangChain",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command")

    # Shared arguments.
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--state", type=str, default="or", help="State filter (e.g. 'or')"
    )
    shared.add_argument(
        "--city", type=str, default=None, help="City filter (e.g. 'portland', 'eugene')"
    )
    shared.add_argument(
        "--max-results", type=int, default=5, help="Maximum number of documents"
    )
    shared.add_argument(
        "--datastore",
        type=str,
        default=None,
        metavar="DATASTORE_ID",
        help="Override the VERTEX_AI_DATASTORE from the environment (e.g. to test an alternate corpus)",
    )

    # Default: single search.
    search_parser = subparsers.add_parser(
        "search", parents=[shared], help="Run a single search query"
    )
    search_parser.add_argument("query", help="Search query text")
    search_parser.add_argument(
        "--answers", type=int, default=5, help="Extractive answers per document"
    )
    search_parser.add_argument(
        "--segments", type=int, default=3, help="Extractive segments per document"
    )
    search_parser.add_argument(
        "--raw", action="store_true", help="Print raw struct_data JSON"
    )
    search_parser.add_argument(
        "--width", type=int, default=100, help="Text wrapping width"
    )

    # Shmoo: sweep extraction params.
    shmoo_parser = subparsers.add_parser(
        "shmoo",
        parents=[shared],
        help="Sweep extraction params to find diminishing returns",
    )
    shmoo_parser.add_argument("query", help="Search query text")
    shmoo_parser.add_argument(
        "--target",
        action="append",
        required=True,
        dest="targets",
        help="Substring to look for in results (repeatable)",
    )
    shmoo_parser.add_argument(
        "--max-answer-sweep",
        type=int,
        default=5,
        help="Max extractive answer count to sweep (API caps at 5)",
    )
    shmoo_parser.add_argument(
        "--max-segment-sweep",
        type=int,
        default=10,
        help="Max extractive segment count to sweep",
    )

    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        raise SystemExit(1)

    state = UsaState.from_maybe_str(args.state)
    city = OregonCity.from_maybe_str(args.city) if args.city else None
    if args.city and city is None:
        print(f"Warning: unrecognized city '{args.city}', no city filter applied.")

    # Resolved once here rather than inside each search, so every request in a
    # run is addressed through the same configuration.
    corpus = CorpusConfig.from_env()
    datastore = args.datastore or corpus.require(DatastoreKey.LAWS)

    if args.command == "shmoo":
        _shmoo(
            args.query,
            state=state,
            city=city,
            max_results=args.max_results,
            targets=args.targets,
            max_answer_sweep=args.max_answer_sweep,
            max_segment_sweep=args.max_segment_sweep,
            datastore=datastore,
            corpus=corpus,
        )
        return

    # "search" command.
    print(f"Query:     {args.query}")
    print(f"Filter:    {filter_builder(state, city)}")
    print(f"Datastore: {datastore}")
    print(f"Docs:      {args.max_results}")
    print(f"Answers:   {args.answers}")
    print(f"Segments:  {args.segments}")
    print()

    response = search(
        args.query,
        state=state,
        city=city,
        max_results=args.max_results,
        max_extractive_answer_count=args.answers,
        max_extractive_segment_count=args.segments,
        datastore_override=datastore,
        corpus=corpus,
    )

    response.display(raw=args.raw, width=args.width)


if __name__ == "__main__":
    main()
