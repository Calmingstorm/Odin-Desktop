"""Odin 4.41.0's tests/test_agent_lifecycle.py: the cases his 4.37.0 to 4.41.0 changed or added."""

from __future__ import annotations

from unittest.mock import AsyncMock

from src.agents.manager import AgentManager


class TestAgentManagerWithStates:
    async def test_send_rejects_terminal_agent(self):
        mgr = AgentManager()
        iter_cb = AsyncMock(return_value={
            "text": "done",
            "tool_calls": [],
            "stop_reason": "end_turn",
        })
        tool_cb = AsyncMock(return_value="ok")
        aid = mgr.spawn(
            label="t", goal="test", channel_id="c1",
            requester_id="u1", requester_name="user",
            iteration_callback=iter_cb, tool_executor_callback=tool_cb,
        )
        await mgr._agents[aid]._task
        result = mgr.send(aid, "hello")
        assert result.startswith(f"Error: Agent '{aid}' (t) ended ")
