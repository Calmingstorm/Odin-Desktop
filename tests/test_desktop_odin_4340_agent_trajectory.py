"""Tests for agent trajectory saving (Round 34).

Covers AgentTrajectoryTurn, AgentTrajectorySaver, _run_agent trajectory
integration, REST API endpoints, module exports, and edge cases.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

from src.agents.manager import (
    AgentInfo,
    _run_agent,
)
from src.agents.trajectory import (
    AgentTrajectorySaver,
)

# ---------------------------------------------------------------------------
# AgentTrajectoryTurn
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ToolIteration reuse
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentTrajectorySaver
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _run_agent trajectory integration
# ---------------------------------------------------------------------------


class TestRunAgentTrajectory:


    async def test_trajectory_saved_on_failure(self, tmp_path):
        saver = AgentTrajectorySaver(directory=str(tmp_path))
        agent = AgentInfo(
            id="t4", label="fail-test", goal="fail",
            channel_id="ch1", requester_id="u1", requester_name="D",
        )

        async def iter_cb(messages, prompt, tools, generation_state=None):
            raise RuntimeError("LLM down")

        await _run_agent(
            agent=agent, system_prompt="s", tools=[],
            iteration_callback=iter_cb,
            tool_executor_callback=AsyncMock(),
            trajectory_saver=saver,
        )

        entry = await saver.find_by_agent_id("t4")
        assert entry is not None
        assert entry["final_state"] == "failed"
        # Provider-free label; the exception detail stays in the journal.
        assert entry["error"] == "model call failed"


# ---------------------------------------------------------------------------
# AgentManager.spawn with trajectory_saver
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# REST API endpoints
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


