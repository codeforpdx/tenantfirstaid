"""Shared SmithDB run queries for the evaluation CLIs."""

import re
from datetime import datetime, timedelta, timezone
from typing import Final

lazy from langsmith import Client
lazy from langsmith.schemas import TracerSession, TracerSessionResult
lazy from langsmith.types import Run, RunQueryV2Params, RunSelectField

# Markdown export limit and fallback for projects without a creation timestamp.
RETENTION_DAYS: Final = 14

# Widens the query window, since local and LangSmith server clocks can disagree.
_CLOCK_SKEW_MARGIN: Final = timedelta(hours=1)

_UUID_RE: Final = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def read_project(client: Client, name_or_id: str) -> TracerSessionResult:
    """Read a LangSmith project by name or UUID."""
    if _UUID_RE.match(name_or_id):
        return client.read_project(project_id=name_or_id)
    return client.read_project(project_name=name_or_id)


async def query_runs(
    client: Client,
    project: TracerSession,
    *fields: RunSelectField,
    min_start_time: datetime | None = None,
    tools: bool = False,
) -> list[Run]:
    """Collect every page of root runs or tool calls with the requested fields."""
    # The SDK fills an omitted project start time with "now", hiding all existing runs.
    match min_start_time:
        case None if "start_time" in project.model_fields_set:
            min_start_time = project.start_time - _CLOCK_SKEW_MARGIN
        case None:
            min_start_time = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    params: RunQueryV2Params = {
        "project_ids": [str(project.id)],
        "min_start_time": min_start_time,
        "max_start_time": datetime.now(timezone.utc) + _CLOCK_SKEW_MARGIN,
        "selects": ["ID", *fields],
    }
    if tools:
        params["run_type"] = "TOOL"
    else:
        params["is_root"] = True
    return [run async for run in client.runs.query(**params)]
