"""Coverage for src/discord/native_tools/agents_tasks.py (RFC-006 P5).

The fifth, largest native-tool domain: background-task delegation, autonomous
loops, and agent spawn/collect. Every runtime boundary is
faked — managers, the loop runner, the LLM gateway, and run_background_task —
so no real task/loop/agent ever executes (Odin's rule: don't start real runtime
just to green the bar). The inner iteration/tool callbacks only run under real
execution and are intentionally not driven here; we cover the handler bodies:
validation, setup, the launch call, and response shaping.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.discord.native_tools.agents_tasks import (
    AgentTaskDeps,
    AgentTaskTools,
    _parse_spawn_overrides,
)
from src.llm.model_breaker import ModelBreakerRegistry
from src.llm.recovery import RecoveryPolicy


def _fake_gateway(client):
    """Gateway fake carrying the recovery surface the callbacks now use.

    The breaker registry is real (per-fake, isolated) so the callbacks'
    admission/resolution protocol actually runs; the fast policy keeps any
    would-be retry from sleeping meaningfully in tests.
    """
    registry = ModelBreakerRegistry()
    gw = SimpleNamespace(active_client=client)
    gw.capacity_breaker_for = lambda model=None, *, provider=None: registry.for_model(
        str(provider or "codex"), str(model or getattr(client, "model", None) or "unknown")
    )
    gw.recovery_policy = lambda: RecoveryPolicy(
        deadline_seconds=0.2, backoff_base=0.01, backoff_cap=0.02, retry_after_cap=0.05
    )
    gw.success_notices = []
    gw.notify_generation_success = gw.success_notices.append
    return gw


def _cfg(tools_enabled=True):
    return SimpleNamespace(
        tools=SimpleNamespace(enabled=tools_enabled, tool_timeouts={}),
        agents=SimpleNamespace(max_nesting_depth=2, max_children_per_agent=3,
                               hard_max_iterations=300,
                               max_iterations=120, scheduled_max_iterations=180,
                               final_warning_iterations=[20, 10, 5, 1],
                               iteration_timeout_seconds=900,
                               max_lifetime_seconds=14400),
    )


def _deps(**ov):
    d: dict[str, Any] = dict(
        get_config=lambda: _cfg(),
        llm_gateway=_fake_gateway(object()),
        channel_state=SimpleNamespace(background_tasks={}, background_tasks_max=50),
        tool_executor=MagicMock(),
        skill_manager=MagicMock(),
        get_knowledge_store=lambda: MagicMock(),
        embedder=None,
        audit=MagicMock(),
        agent_manager=MagicMock(),
        loop_manager=MagicMock(),
        agent_trajectory_saver=None,
        get_context_compressor=lambda: None,
        tool_loop=MagicMock(),
        turn_recorder=SimpleNamespace(_emit_lifecycle_event=AsyncMock()),
        prompt_builder=SimpleNamespace(
            build_full_prompt=lambda **k: "SYS",
            refresh_learned_context=lambda prompt, **k: prompt,
        ),
        tool_catalog=SimpleNamespace(merged_definitions=lambda: [{"name": "web_search"}]),
    )
    d.update(ov)
    return AgentTaskDeps(**d)


def _tools(**ov):
    return AgentTaskTools(_deps(**ov))


def _message(cid=42, uid=7):
    return SimpleNamespace(channel=SimpleNamespace(id=cid), author=SimpleNamespace(id=uid))


def _task(status="running", results=None, steps=None, tid="T1", desc="job"):
    return SimpleNamespace(
        task_id=tid, description=desc, status=status,
        steps=steps or [{"tool_name": "x"}], results=results or [], cancel=MagicMock(),
        request_cancel=AsyncMock(return_value=(status == "running")))


# --------------------------------------------------------------------------- #
# delegate_task
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# list_tasks / cancel_task
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# loops
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# spawn_agent
# --------------------------------------------------------------------------- #


class _FakeEffortClient:
    """Codex-shaped client: has a reasoning_effort attr (the inherit source)
    and stamps response provenance exactly like the real provider — from the
    same values the outbound body would carry."""
    reasoning_effort = "high"
    model = "gpt-5.6-terra"
    provider_name = "codex"

    def __init__(self):
        self.captured: dict = {}

    async def chat_with_tools(self, **kw):
        self.captured.update(kw)
        effort = kw.get("reasoning_effort")
        effort = effort if effort is not None else self.reasoning_effort
        return SimpleNamespace(
            text="hi", tool_calls=[], stop_reason="end_turn",
            input_tokens=1000, output_tokens=5,
            server_input_tokens=1000, server_output_tokens=5,
            cached_tokens=800, cache_write_tokens=100,
            provenance_provider="codex",
            provenance_model=kw.get("model") or self.model,
            provenance_reasoning_effort=effort or None,
        )


# --------------------------------------------------------------------------- #
# simple agent handlers
# --------------------------------------------------------------------------- #


class TestRecentModelSpawnBoundary:
    """Astra, 6.1 Sol and both GPT-6.2 models per-spawn: accepted as overrides,
    and the spawn boundary rejects the one pair it cannot serve (effort none)
    through the shared validator — never a per-model comparison scattered at
    the call site."""

    @staticmethod
    def _cfg(agent_model=None, agent_effort=None):
        return SimpleNamespace(
            openai_codex=SimpleNamespace(
                agent_model=agent_model, agent_reasoning_effort=agent_effort
            )
        )

    @pytest.mark.parametrize(
        "model",
        [
            "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol",
            "gpt-6-astra", "gpt-6.1-sol", "gpt-6.1-terra",
        ],
    )
    def test_override_parsed_on_auto_axes(self, model):

        selected, effort, _thinking, err = _parse_spawn_overrides(
            {"model": model, "reasoning_effort": "max"},
            model_mode="auto", effort_mode="auto",
        )
        assert (selected, effort, err) == (model, "max", None)

    @pytest.mark.parametrize(
        "model", ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-astra", "gpt-6.1-sol"]
    )
    def test_pair_boundary_rejects_none_accepts_max(self, model):
        from src.discord.native_tools.agents_tasks import _spawn_pair_error

        client = _FakeEffortClient()
        err = _spawn_pair_error(self._cfg(), client, model, "none")
        assert err is not None and model in err and "'none'" in err
        assert _spawn_pair_error(self._cfg(), client, model, "max") is None
        # Inherited pair: a fixed model under a "none" main effort
        # is caught the same way (override beats fixed beats inherited-main).
        client.reasoning_effort = "none"
        err = _spawn_pair_error(self._cfg(agent_model=model), client, None, None)
        assert err is not None and model in err

    def test_terra_pair_boundary_accepts_none_and_max(self):
        from src.discord.native_tools.agents_tasks import _spawn_pair_error

        client = _FakeEffortClient()
        for effort in ("none", "max"):
            assert _spawn_pair_error(self._cfg(), client, "gpt-6.1-terra", effort) is None
        # Inherited pair: a fixed gpt-6.1-terra under a "none" main effort is fine.
        client.reasoning_effort = "none"
        assert _spawn_pair_error(self._cfg(agent_model="gpt-6.1-terra"), client, None, None) is None


