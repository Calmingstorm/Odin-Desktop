"""Agent result dispatch alongside the new Sound owner, without Discord tiers."""

import asyncio
import json
from unittest.mock import AsyncMock

from tests.test_desktop_post_file_retained import d17_graph as graph_fixture
from tests.test_desktop_post_file_retained import run_tool

graph = graph_fixture


async def test_byte_complete_dispatch_pages_after_eviction(graph):
    engine, requests, _, _, _, cid, _ = graph
    deps = engine.deps
    assert "sound" in deps.native_tools.owners
    deps.background_work_ready = True
    manager = deps.agent_manager
    text = "é水🌍\n" * 90 + "unique-tail"
    aid = manager.spawn(
        label="worker", goal="test", channel_id=cid, requester_id=requests.authority.owner_id,
        requester_name="user", trajectory_saver=deps.agent_trajectory_saver,
        iteration_callback=AsyncMock(return_value={
            "text": text, "tool_calls": [], "stop_reason": "end_turn"}),
        tool_executor_callback=AsyncMock(),
    )
    await manager._agents[aid]._task
    cleanup = manager._cleanup_tasks.pop(aid)
    cleanup.cancel()
    await asyncio.gather(cleanup, return_exceptions=True)
    assert manager._remove_agent(aid)
    pages, cursor = [], ""
    while cursor is not None:
        result = await run_tool(graph, "get_agent_results", {
            "agent_id": aid, "cursor": cursor, "limit": 397})
        page = json.loads(result)
        assert 0 < len(page["preview"].encode()) <= 397
        pages.append(page["preview"])
        cursor = page["cursor"]
    assert len(pages) > 1 and "".join(pages) == text
