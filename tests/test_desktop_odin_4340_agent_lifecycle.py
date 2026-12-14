"""Tests for agent worker lifecycle state machine (Round 31).

Covers AgentState enum, AgentStateMachine transitions and history,
InvalidStateTransition, AgentInfo integration, _run_agent lifecycle
with typed states, recovery logic, and backward compatibility.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from src.agents.manager import (
    AgentInfo,
    AgentState,
    _call_llm_with_recovery,
)

# ---------------------------------------------------------------------------
# AgentState enum
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# VALID_TRANSITIONS
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# InvalidStateTransition
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# StateTransition
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentStateMachine
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentStateMachine — recovery path
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentInfo backward compatibility
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentManager — live per-channel admission limit
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentManager — spawn / list / kill with state machine
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _run_agent — lifecycle transitions
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Recovery logic — _call_llm_with_recovery
# ---------------------------------------------------------------------------

class TestLLMRecovery:


    # Deliberate pin amendments (2026-07-30, design settled with Odin):
    # transient-failure recovery moved INSIDE the iteration callback via the
    # shared deadline policy (src/llm/recovery.py). The manager keeps only
    # the wall; the old EXECUTING→RECOVERING→EXECUTING single-retry ladder —
    # which retried programming defects via bare except — is gone. These
    # tests pin its absence.


    async def test_exception_fails_fast_no_second_call(self):
        # The old ladder would have made a second call and "recovered" —
        # that second call must never happen now.
        agent = AgentInfo(
            id="r6", label="test", goal="test",
            channel_id="c1", requester_id="u1", requester_name="user",
        )
        agent.transition(AgentState.READY)
        agent.transition(AgentState.EXECUTING)

        call_count = 0
        original_wait_for = asyncio.wait_for

        async def err_then_ok(coro, *, timeout=None):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                try:
                    coro.close()
                except:  # noqa: E722 — deliberate maximum-breadth catch; narrowing changes cancellation semantics
                    pass
                raise ConnectionError("transient error")
            return await original_wait_for(coro, timeout=timeout)

        iter_cb = AsyncMock(return_value={"text": "ok", "tool_calls": []})

        with patch("src.agents.manager.asyncio.wait_for", side_effect=err_then_ok):
            result = await _call_llm_with_recovery(agent, iter_cb, "sys", [])

        assert result is None
        assert call_count == 1
        assert agent.state == AgentState.FAILED
        # The stored error is a provider-free label since 2026-12-11 (the
        # parent may repeat it to a user); the detail is in the journal.
        assert agent.error == "model temporarily unavailable"
        assert agent.recovery_attempts == 0


# ---------------------------------------------------------------------------
# _run_agent full lifecycle with recovery
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentManager.check_health with state machine
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# AgentManager.cleanup with state machine
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# wait_for_agents with state machine
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# spawn_group with state machine
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Tool execution within agent lifecycle
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Module exports
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Per-agent timeout snapshot + lifetime deadline (configurable, PR #226)
# ---------------------------------------------------------------------------

def _exec_agent(**overrides) -> AgentInfo:
    """AgentInfo in EXECUTING state, ready for _call_llm_with_recovery."""
    kw = dict(
        id="pt1", label="test", goal="test",
        channel_id="c1", requester_id="u1", requester_name="user",
    )
    kw.update(overrides)
    agent = AgentInfo(**kw)
    agent.transition(AgentState.READY)
    agent.transition(AgentState.EXECUTING)
    return agent


class TestPerAgentTimeoutSnapshot:


    async def test_timeout_stores_readable_error(self):
        agent = _exec_agent(iteration_timeout=77.0, max_lifetime=100000.0)

        async def always_timeout(coro, *, timeout=None):
            try:
                coro.close()
            except Exception:
                pass
            raise TimeoutError()

        iter_cb = AsyncMock(return_value={"text": "x", "tool_calls": []})
        with patch("src.agents.manager.asyncio.wait_for", side_effect=always_timeout):
            result = await _call_llm_with_recovery(agent, iter_cb, "sys", [])

        assert result is None
        assert agent.state == AgentState.FAILED
        # str(asyncio.TimeoutError()) is "" — the stored error must never be empty
        assert agent.error == "model timed out after 77 s"

    async def test_empty_string_exception_stores_readable_error(self):
        agent = _exec_agent(iteration_timeout=77.0, max_lifetime=100000.0)

        async def raise_bare(coro, *, timeout=None):
            try:
                coro.close()
            except Exception:
                pass
            raise ConnectionError()  # str() == ""

        iter_cb = AsyncMock(return_value={"text": "x", "tool_calls": []})
        with patch("src.agents.manager.asyncio.wait_for", side_effect=raise_bare):
            result = await _call_llm_with_recovery(agent, iter_cb, "sys", [])

        assert result is None
        assert agent.state == AgentState.FAILED
        assert agent.error == "model temporarily unavailable"


class TestAgentErrorTextSanitized:
    """agent.error and state-transition reasons surface through the agent
    API, the WebUI detail modal, collect results, and saved trajectories
    (error + state_history) — both failure paths must store the bounded
    formatter summary, never raw exception text (2026-08-14 edge incident:
    provider errors can carry whole HTML pages)."""

    HTML_ERR = RuntimeError("<html><body>@everyone edge page</body></html>")

    def _agent(self, agent_id: str) -> AgentInfo:
        agent = AgentInfo(
            id=agent_id, label="test", goal="test",
            channel_id="c1", requester_id="u1", requester_name="user",
        )
        agent.transition(AgentState.READY)
        agent.transition(AgentState.EXECUTING)
        return agent

    async def test_recovery_terminal_error_sanitized(self):
        agent = self._agent("san1")
        iter_cb = AsyncMock(side_effect=self.HTML_ERR)

        result = await _call_llm_with_recovery(agent, iter_cb, "sys", [])

        assert result is None
        assert agent.state == AgentState.FAILED
        assert agent.error == "model call failed"
        assert "<html" not in agent.error.lower()
        assert "@everyone" not in agent.error
        failed = [t for t in agent.state_history if t.to_state == AgentState.FAILED]
        assert failed and "<html" not in failed[-1].reason.lower()
        assert "@everyone" not in failed[-1].reason


    async def test_empty_message_exception_gets_a_label_and_logs_its_type(self, caplog):
        agent = self._agent("san3")
        iter_cb = AsyncMock(side_effect=ValueError())

        await _call_llm_with_recovery(agent, iter_cb, "sys", [])
        assert agent.error == "model call failed"
        # The exception type stays in the journal for the operator.
        assert any(
            r.exc_info and r.exc_info[0] is ValueError for r in caplog.records
        )


