"""Lets a coding agent check its own changes against outages that already happened.

    claude mcp add incident-agent -- uv run --directory /path/to/backend --group mcp python -m app.mcp_server

Runs on your machine over stdio and makes no network or model calls. The checks
run the proposed code in the replay lab's restricted child process, which stops
accidents and isn't a sandbox for hostile code (see app/lab/sandbox.py).
"""

from __future__ import annotations

from typing import Annotated, Any

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .lab import experiment, gate, patching
from .lab.runner import LabError

server = MCPServer(
    "incident-agent",
    instructions=(
        "Replays past outages to test code changes. Before you propose a change to a guarded service, call "
        "check_change with its diff. If it's blocked, the change would bring an old outage back: read the "
        "first error, fix the cause, and check again. Results describe a replica of the service, not "
        "production."
    ),
)
READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False)
Service = Annotated[str, Field(description="A service name from list_guards")]


def _known(service: str) -> str:
    if service not in experiment.scenarios():
        raise ToolError(f"No replica of {service!r}. There are: {', '.join(sorted(experiment.scenarios()))}")
    return service


@server.tool(title="List guarded services", annotations=READ_ONLY)
def list_guards() -> list[dict[str, Any]]:
    """The services with a past outage to check against, and the conditions each check replays."""
    return [gate.describe(s) for s in sorted(experiment.scenarios())]


@server.tool(title="Explain a past outage", annotations=READ_ONLY)
def explain_outage(service: Service) -> dict[str, Any]:
    """What broke a service: the cause, what else it needed, which fixes held, and what the replay assumes."""
    return experiment.brief(experiment.get(_known(service)))


@server.tool(title="Read a service's code", annotations=READ_ONLY)
def read_service(service: Service) -> dict[str, str]:
    """The current code of a guarded service, by path. Write your diff against this."""
    return gate.main_tree(_known(service))


@server.tool(title="Check a change", annotations=READ_ONLY)
def check_change(
    service: Service,
    diff: Annotated[str, Field(description="A unified diff, as `git diff` prints it", max_length=60_000)],
) -> dict[str, Any]:
    """Replay the service's outage with a change applied. "blocked" means the outage comes back."""
    try:
        result = gate.check(_known(service), diff)
    except (patching.PatchError, LabError) as exc:
        raise ToolError(f"The change couldn't be tested: {exc}") from exc
    return {
        "verdict": result["verdict"],
        "guards_against": result["guard"]["title"],
        "most_requests_that_may_fail_pct": result["limit_pct"],
        "replayed": [
            {
                "conditions": c["title"],
                "requests_failed_pct": c["error_pct"],
                "ok": c["ok"],
                "blocks": c["blocks"],
                "why": c.get("note") or next((e["message"] for e in c["errors_seen"]), None),
            }
            for c in result["checks"]
        ],
        "files_changed": result["files"],
    }


if __name__ == "__main__":
    server.run()
