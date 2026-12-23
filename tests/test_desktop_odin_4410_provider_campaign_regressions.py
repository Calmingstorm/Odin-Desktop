"""Odin 4.41.0's tests/test_provider_campaign_regressions.py:
the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's configuration has no Discord section.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config.schema import Config
from src.discord.llm_gateway import LLMGateway
from src.llm.openai_compatible import OpenAICompatibleClient


def config(**kwargs):
    return Config(**kwargs)


def gateway(config, **kwargs):
    defaults = dict(
        codex_client=None,
        ollama_client=None,
        kimi_client=None,
        subsystem_guard=None,
        auxiliary_llm_client=None,
        cost_tracker=None,
    )
    return LLMGateway(
        get_config=lambda: config,
        sessions=MagicMock(),
        reflector=MagicMock(),
        **(defaults | kwargs),
    )


def _compatible_primary(preset, **settings):
    model = "deepseek-v4-flash" if preset == "deepseek" else "vendor/model"
    if preset == "openrouter":
        settings["base_url"] = "https://openrouter.ai/api/v1"
    cfg = config(
        llm_provider={"model": f"compat:{model}"},
        openai_compatible={"enabled": True, "model": model, "preset": preset, **settings},
    )
    endpoint = cfg.openai_compatible
    client = OpenAICompatibleClient(
        "fixture", model="client-default", base_url=endpoint.base_url, provider_name="compat",
        reasoning_dialect=LLMGateway._compatible_reasoning_dialect(endpoint),
    )
    client._request_with_retry = AsyncMock(return_value={
        "choices": [{"message": {"content": "complete"}, "finish_reason": "stop"}],
    })
    return gateway(cfg, compatible_client=client), client._request_with_retry


def _reasoning_fields(body):
    fields = {"thinking", "reasoning", "reasoning_effort", "enable_thinking", "thinking_mode"}
    return {key: value for key, value in body.items() if key in fields}


@pytest.mark.parametrize(("preset", "settings", "expected"), [
    ("deepseek", {"reasoning_effort": "none"}, {"thinking": {"type": "disabled"}}),
    ("deepseek", {"thinking_mode": "enabled"}, {"thinking": {"type": "enabled"}}),
    ("zai", {"reasoning_effort": "high"}, {"thinking": {"type": "enabled"}}),
    ("qwen", {"reasoning_effort": "low"}, {"enable_thinking": False, "thinking_mode": "fast"}),
    ("openai", {"reasoning_effort": "medium"}, {"reasoning_effort": "medium"}),
    ("openrouter", {"reasoning_effort": "high"},
     {"reasoning": {"enabled": True, "effort": "high"}}),
    ("custom", {"reasoning_dialect": "none", "reasoning_effort": "high"}, {}),
])
async def test_direct_compatible_reasoning_matches_tool_request(preset, settings, expected):
    gw, request = _compatible_primary(preset, **settings)
    direct = await gw.chat([], "guest", max_tokens=73)
    serving = gw.capture_serving_identity()
    tool = await gw.call_with_tools(
        messages=[], system="regular", tools=[], serving_identity=serving,
        reasoning_effort=serving.reasoning_effort,
    )
    guest_body, tool_body = [call.args[0] for call in request.await_args_list]
    assert guest_body["model"] == tool_body["model"] == serving.model
    assert guest_body["max_tokens"] == 73 and "tools" not in guest_body
    assert _reasoning_fields(tool_body) == expected
    assert _reasoning_fields(guest_body) == expected
    assert direct.provenance_reasoning_effort == tool.provenance_reasoning_effort


@pytest.mark.parametrize(("preset", "expected"), [
    ("deepseek", {"thinking": {"type": "adaptive"}}),
    ("qwen", {"enable_thinking": True, "thinking_mode": "auto"}),
    ("openai", {}),
    ("openrouter", {"reasoning": {"enabled": True}}),
])
async def test_direct_compatible_reasoning_keeps_unconfigured_preset_defaults(preset, expected):
    gw, request = _compatible_primary(preset)
    result = await gw.chat([], "guest")
    assert _reasoning_fields(request.await_args.args[0]) == expected
    assert result.provenance_reasoning_effort is None
