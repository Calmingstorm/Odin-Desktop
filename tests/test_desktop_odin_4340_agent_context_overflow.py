"""Agent context-overflow recovery (design settled with Odin, 2026-08-09).

The constraint these tests enforce, near-verbatim from Aaron: the fix must
NOT change how agents behave today except where today's behavior is death by
``context_length_exceeded``. Hence the load-bearing pin: an agent that never
overflows receives byte-for-byte identical payloads and callback call counts
with the recovery machinery present.
"""

from __future__ import annotations

import asyncio
import copy

from src.agents.manager import (
    AgentManager,
    _fallback_budget_snapshot,
)
from src.llm.context_compressor import (
    estimate_message_chars,
)
from src.llm.errors import LLMRequestError

# The no-provider fallback ladder (unknown-model snapshot): what legacy and
# non-codex spawn paths recover against. Rung names keep the old constants'
# roles — first rescue target, then the rescue-ceiling rung.
_FALLBACK_LADDER = _fallback_budget_snapshot().ladder
_RUNG_PRIMARY = _FALLBACK_LADDER[0]
_RUNG_AGGRESSIVE = _FALLBACK_LADDER[-1]


def _overflow_error() -> LLMRequestError:
    return LLMRequestError(
        'Codex stream failed: error: {"type": "error", "error": '
        '{"type": "invalid_request_error", "code": "context_length_exceeded"}}',
        provider="codex",
        model="gpt-5.6-terra",
        code="context_length_exceeded",
    )


def _iteration(i: int, size: int) -> list[dict]:
    return [
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": f"tu_{i}", "name": "web_search", "input": {"q": str(i)}}
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": f"tu_{i}",
                    "content": f"result-{i}:" + ("x" * size),
                }
            ],
        },
    ]


def _messages(n_iterations: int, size: int) -> list[dict]:
    msgs: list[dict] = [{"role": "user", "content": "TASK: research the thing"}]
    for i in range(n_iterations):
        msgs.extend(_iteration(i, size))
    return msgs


def _pairing_valid(messages: list[dict]) -> bool:
    """Every tool_result must follow a tool_use with the matching id."""
    seen_uses: set[str] = set()
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                seen_uses.add(block.get("id"))
            elif block.get("type") == "tool_result":
                if block.get("tool_use_id") not in seen_uses:
                    return False
    return True


class _Harness:
    """Drive AgentManager with a scripted iteration callback."""

    def __init__(self, script):
        # script: callable(call_index, messages) -> response dict or raises
        self.calls: list[list[dict]] = []
        self.script = script

    async def iteration_callback(self, messages, system_prompt, tools, generation_state=None):
        self.calls.append(copy.deepcopy(messages))
        return await self.script(len(self.calls), messages)

    def spawn(self, mgr: AgentManager) -> str:
        return mgr.spawn(
            label="t",
            goal="go",
            channel_id="c1",
            requester_id="u1",
            requester_name="user",
            iteration_callback=self.iteration_callback,
            tool_executor_callback=self._tool_cb,
        )

    async def _tool_cb(self, name, tool_input):
        return "tool-ok"


async def _run_to_terminal(mgr: AgentManager, agent_id: str) -> None:
    await mgr._agents[agent_id]._task
    await asyncio.sleep(0)


def agent_to_dict(mgr, agent):
    for name in ("_agent_dict", "agent_to_dict"):
        fn = getattr(mgr, name, None)
        if fn:
            return fn(agent)
    return {"context_recoveries": agent.context_recoveries}


class TestOverflowRecovery:

    async def test_second_overflow_uses_aggressive_target_then_existing_failure(self):
        big = _messages(40, 30_000)

        async def script(n, messages):
            messages.clear()
            messages.extend(copy.deepcopy(big))
            raise _overflow_error()

        h = _Harness(script)
        mgr = AgentManager()
        agent_id = h.spawn(mgr)
        await _run_to_terminal(mgr, agent_id)
        agent = mgr._agents[agent_id]

        # Exactly two emergency passes, then the existing failure handling —
        # no loops.
        assert len(h.calls) == 3
        assert estimate_message_chars(h.calls[2]) <= _RUNG_AGGRESSIVE
        assert agent.state.name == "FAILED"
        assert agent.error == "request too large for the model"  # provider-free label
        assert [r["attempt"] for r in agent.context_recoveries] == [1, 2]


class TestRound2AuthoritativePlanPins:


    async def test_three_argument_callback_is_explicitly_unsupported(self):
        """The manager contract requires the frozen-generation channel; a
        legacy three-argument callback fails loudly rather than half-working."""
        from src.agents.manager import AgentInfo, _call_llm_with_recovery

        async def legacy_callback(messages, system, tools):
            return {"text": "wrong", "tool_calls": [], "stop_reason": "end_turn"}

        agent = AgentInfo(
            id="legacy",
            label="l",
            goal="g",
            channel_id="c",
            requester_id="u",
            requester_name="user",
        )
        agent.iteration_timeout = 10
        result = await _call_llm_with_recovery(
            agent, legacy_callback, "sys", [], generation_state={}
        )
        assert result is None
        assert agent.state.name == "FAILED"
        assert agent.error == "model call failed"  # detail stays in the journal
