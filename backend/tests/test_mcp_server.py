"""The server coding agents talk to, through a real MCP client session."""

import asyncio

from mcp import Client

from app.lab import gate
from app.mcp_server import server


def _call(name: str, arguments: dict | None = None):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, arguments or {})

    return asyncio.run(go())


def test_an_agent_can_find_check_and_understand_a_bad_change():
    services = {g["service"] for g in _call("list_guards").structured_content["result"]}
    assert "checkout-service" in services
    bad = next(c for c in gate.sample_changes() if c["id"] == "three-d-secure")
    result = _call("check_change", {"service": bad["service"], "diff": bad["diff"]})
    assert result.structured_content["verdict"] == "blocked"
    incident = result.structured_content["replayed"][1]
    assert not incident["ok"] and "QueuePool" in incident["why"]


def test_mistakes_come_back_as_errors_the_agent_can_read():
    for arguments in (
        {"service": "nope", "diff": "x"},
        {"service": "checkout-service", "diff": "not a diff"},
    ):
        result = _call("check_change", arguments)
        assert result.is_error and result.content[0].text


def test_every_tool_is_marked_read_only():
    async def go():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    tools = asyncio.run(go())
    assert {t.name for t in tools} == {"list_guards", "explain_outage", "read_service", "check_change"}
    assert all(t.annotations.read_only_hint and t.description for t in tools)
