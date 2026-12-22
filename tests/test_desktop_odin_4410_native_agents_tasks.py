"""Odin 4.41.0's tests/test_native_agents_tasks.py:
the cases his 4.37.0 to 4.41.0 changed or added.

Desktop starts an agent only for an admitted request.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from src.config.schema import (
    OpenAICodexConfig,
    OpenAICompatibleConfig,
    OpenAICompatibleModelProfile,
)
from src.discord.native_tools.agents_tasks import AgentTaskDeps, AgentTaskTools
from src.llm.model_breaker import ModelBreakerRegistry
from src.llm.recovery import RecoveryPolicy
from tests.desktop_adapters.carry_4410 import agent_tools, request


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


class TestCompatibleSpawnEligibility:
    @staticmethod
    def _config(
        *,
        model="compat:vendor/agent",
        total_window=100_000,
        max_output=10_000,
        thinking=None,
        supports_thinking=False,
        dialect="none",
    ):
        cfg = _cfg()
        cfg.agents.model = model
        cfg.agents.thinking_mode = thinking
        cfg.openai_codex = OpenAICodexConfig()
        cfg.openai_compatible = OpenAICompatibleConfig(
            enabled=True,
            preset="custom",
            reasoning_dialect=dialect,
            model_profiles={
                "vendor/agent": OpenAICompatibleModelProfile(
                    total_window_tokens=total_window,
                    max_output_tokens=max_output,
                    supports_thinking_mode=supports_thinking,
                )
            },
        )
        return cfg

    @staticmethod
    def _gateway(model="vendor/agent"):
        client = SimpleNamespace(provider_name="compat", model="main-default")
        serving = SimpleNamespace(provider="compat", client=client, model=model)
        gateway = _fake_gateway(object())
        gateway.capture_agent_serving_identity = MagicMock(return_value=serving)
        gateway.capture_serving_identity = MagicMock(return_value=serving)
        return gateway, serving

    async def test_explicit_thinking_mode_rejects_codex_and_unsupported_compatible_models(self):
        codex_cfg = self._config(model="gpt-5.6-sol")
        codex_gateway = _fake_gateway(
            SimpleNamespace(model="gpt-5.6-sol", reasoning_effort="medium")
        )
        codex_gateway.capture_agent_serving_identity = MagicMock(
            return_value=SimpleNamespace(
                provider="codex",
                client=codex_gateway.active_client,
                model="gpt-5.6-sol",
            )
        )
        codex_tools = agent_tools(get_config=lambda: codex_cfg, llm_gateway=codex_gateway)
        codex_result = await codex_tools._handle_spawn_agent(
            request(), {"label": "codex", "goal": "invalid axis", "thinking_mode": "enabled"}
        )

        compat_cfg = self._config(supports_thinking=False)
        compat_gateway, _ = self._gateway()
        compat_tools = agent_tools(get_config=lambda: compat_cfg, llm_gateway=compat_gateway)
        compat_result = await compat_tools._handle_spawn_agent(
            request(), {"label": "compat", "goal": "invalid axis", "thinking_mode": "adaptive"}
        )

        assert "thinking_mode is not supported" in codex_result
        assert "thinking_mode is not supported" in compat_result
        codex_tools._agent_manager.spawn.assert_not_called()
        compat_tools._agent_manager.spawn.assert_not_called()
