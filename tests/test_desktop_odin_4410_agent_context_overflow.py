"""Odin 4.41.0's tests/test_agent_context_overflow.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

import asyncio
import copy

from src.agents.manager import AgentManager, _fallback_budget_snapshot
from src.llm.context_compressor import estimate_message_chars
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


class TestOverflowRecovery:
    async def test_a_rung_the_payload_already_fits_is_recorded_and_not_resent(self):
        # #826: under the first rung but over the second (no images). The first rung
        # would return the same request, so it is recorded as unchanged and skipped.
        mid = _messages(40, 10_000)  # about 401K characters
        assert _RUNG_AGGRESSIVE < estimate_message_chars(mid) <= _RUNG_PRIMARY

        async def script(n, messages):
            if n == 1:
                messages.clear()
                messages.extend(copy.deepcopy(mid))
                raise _overflow_error()
            return {"text": "DONE: ok", "tool_calls": [], "stop_reason": "end_turn"}

        h = _Harness(script)
        mgr = AgentManager()
        agent_id = h.spawn(mgr)
        await _run_to_terminal(mgr, agent_id)
        agent = mgr._agents[agent_id]
        assert agent.state.name in ("COMPLETED", "READY"), agent.error
        assert len(h.calls) == 2
        assert estimate_message_chars(h.calls[1]) <= _RUNG_AGGRESSIVE
        assert [(r["attempt"], r.get("unchanged")) for r in agent.context_recoveries] == [
            (1, True), (2, None),
        ]
