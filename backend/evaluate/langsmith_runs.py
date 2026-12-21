"""Shared SmithDB run queries for the evaluation CLIs."""

import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from langsmith import Client
from langsmith.types import Run, RunQueryV2Params, RunSelectField

# Match the workspace's trace retention, not the query API's one-day default.
RETENTION_DAYS = 14

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def read_project(client: Client, name_or_id: str):
    """Read a LangSmith project by name or UUID."""
    if _UUID_RE.match(name_or_id):
        return client.read_project(project_id=name_or_id)
    return client.read_project(project_name=name_or_id)


async def query_runs(
    client: Client,
    project_id: UUID | str,
    *fields: RunSelectField,
    min_start_time: datetime | None = None,
    tools: bool = False,
) -> list[Run]:
    """Collect every page of root runs or tool calls with the requested fields."""
    since = min_start_time or datetime.now(timezone.utc) - timedelta(
        days=RETENTION_DAYS
    )
    params: RunQueryV2Params = {
        "project_ids": [str(project_id)],
        "min_start_time": since,
        "selects": ["ID", *fields],
    }
    if tools:
        params["run_type"] = "TOOL"
    else:
        params["is_root"] = True
    return [run async for run in client.runs.query(**params)]
