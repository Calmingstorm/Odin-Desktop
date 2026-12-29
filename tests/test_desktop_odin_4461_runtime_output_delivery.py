"""Odin 4.46.1's scoped autonomous MCP delivery through Desktop's bound runner."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from src.tools.mcp.outcomes import MCPToolOutcome
from src.tools.runtime_delivery import execution_delivery_scope
from tests import test_desktop_engine_services

graph = test_desktop_engine_services.graph


async def test_autonomous_mcp_dispatch_retains_before_model_cap(graph):
    requests, engine, _, _, cid = graph
    owner = requests.authority.owner_id
    message = requests._register_background("loop", "echo", "Read the result", cid, owner)
    name = "mcp_fixture_echo"
    text = "MCP beginning\n" + "\\\"界\n" * 9000 + "MCP end"
    manager = SimpleNamespace(
        has_tool=lambda tool: tool == name,
        execute=AsyncMock(return_value=MCPToolOutcome(
            text=text, server="fixture", tool="echo", generation=1,
            negotiated_version="test", status="ok")),
    )
    engine.deps.mcp_dispatch.bind(manager)
    dispatch = engine.runner.dispatch_loop_tool_inner
    async with requests.background_execution(message):
        # Desktop inherits the caller's tool scope rather than editing the sealed request.
        with execution_delivery_scope(owner, cid, allowed_tools=["get_tool_output", name]):
            result = await dispatch(name, {}, message, owner)
            assert result.ok
            assert len(result.output) <= 12000
            page = json.loads(result.output)
            parts = [page["head"]]
            assert page["cursor"]
            while page["cursor"]:
                result = await dispatch("get_tool_output", {"cursor": page["cursor"]},
                                        message, owner)
                assert result.ok
                assert len(result.output) <= 12000
                page = json.loads(result.output)
                parts.append(page["text"])
            assert "".join(parts) == text
    manager.execute.assert_awaited_once_with(name, {})
