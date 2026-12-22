"""Odin 4.41.0's tests/test_model_hints.py: the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's configuration has no Discord section, and a tool is offered only once it is ready.
"""

from types import SimpleNamespace

import pytest

from src.config.schema import (
    AgentsConfig,
    Config,
    OpenAICompatibleConfig,
    OpenAICompatibleModelProfile,
)
from src.discord.tool_catalog import ToolCatalog
from src.tools.agent_tool_policy import apply_agent_axis_policy
from src.tools.model_hints import seed_entry
from src.tools.registry import get_documentation_tool_definitions, get_tool_definitions


def _spawn(config, rollup=None):
    defs = apply_agent_axis_policy(
        get_documentation_tool_definitions(), config, usage_rollup=rollup)
    return next(tool for tool in defs if tool["name"] == "spawn_agent")


@pytest.mark.parametrize(
    "dialect, saved, expected",
    [
        ("openrouter_reasoning", "enabled", "configured default"),
        ("openai_reasoning_effort", "disabled", "configured default"),
        ("qwen_reasoning_effort", "adaptive", "configured default"),
        ("thinking_type", "enabled", "enabled"),
        ("glm_thinking", "disabled", "disabled"),
        ("qwen_legacy", "adaptive", "adaptive"),
    ],
)
def test_served_reasoning_facts_scope_saved_thinking_to_the_model(dialect, saved, expected):
    # The OpenRouter URL alone sets the effort dialect during normal config validation.
    endpoint = (
        {"base_url": "https://openrouter.ai/api/v1"}
        if dialect == "openrouter_reasoning"
        else {"preset": "custom", "reasoning_dialect": dialect}
    )
    config = Config.model_validate({
        "agents": {
            "model": "auto", "thinking_mode": saved,
            "auto_model_allowlist": ["compat:vendor/model"],
        },
        "openai_compatible": {
            **endpoint, "enabled": True, "model": "vendor/model",
            "model_profiles": {"vendor/model": {
                "total_window_tokens": 200_000, "max_output_tokens": 16_000,
                # A native thinking flag cannot override an effort-only wire dialect.
                "supports_thinking_mode": dialect != "openrouter_reasoning",
                "supports_reasoning": True,
            }},
        },
    })
    catalog = ToolCatalog(
        get_config=lambda: config, skill_manager=SimpleNamespace(get_tool_definitions=list),
        get_builtin_definitions=lambda: get_tool_definitions(readiness={"spawn_agent": True}),
    )
    tool = next(t for t in catalog.merged_definitions() if t["name"] == "spawn_agent")
    props = tool["input_schema"]["properties"]
    assert props["model"]["enum"] == ["compat:vendor/model"]
    assert ("reasoning_effort" in props) == (expected == "configured default")
    for text in (tool["description"], props["model"]["description"]):
        assert f"reasoning control {dialect} ({expected})" in text
    assert config.agents.thinking_mode == saved


@pytest.mark.parametrize("preset", ["custom", "openai"])
@pytest.mark.parametrize("source", ["profile", "operator", "neither"])
def test_unscoped_codex_names_never_import_native_copy(preset, source):
    from src.tools.defs.agents import SPAWN_MODEL_DESCRIPTIONS

    models = [name for name, _ in SPAWN_MODEL_DESCRIPTIONS]
    refs = [f"compat:{name}" for name in models]
    config = SimpleNamespace(
        agents=AgentsConfig(
            model="auto", auto_model_allowlist=refs,
            model_selection_hints=(
                {ref: "use for extraction" for ref in refs} if source == "operator" else {}
            ),
        ),
        openai_codex=SimpleNamespace(enabled=False, agent_reasoning_effort="auto"),
        openai_compatible=OpenAICompatibleConfig(
            enabled=True, preset=preset, model=models[0],
            model_profiles={
                name: OpenAICompatibleModelProfile(
                    total_window_tokens=120_000, max_output_tokens=20_000,
                    selection_hint="short summaries only" if source != "neither" else None,
                ) for name in models
            },
        ),
    )
    tool = _spawn(config)
    model = tool["input_schema"]["properties"]["model"]
    assert model["enum"] == refs
    for text in (tool["description"], model["description"]):
        for name in models:
            assert seed_entry(name)["clause_hint"] not in text
            assert seed_entry(name)["property_hint"] not in text
        assert text.count("context 120,000; max output 20,000") == len(models)
        if source == "profile":
            assert text.count("profile operator hint: short summaries only") == len(models)
        elif source == "operator":
            assert text.count("operator hint: use for extraction") == len(models)
            assert "short summaries only" not in text
        else:
            assert text.count("add an operator hint") == len(models)


def test_unscoped_generic_hint_stays_labelled_below_profile_hint():
    cfg = SimpleNamespace(
        agents=AgentsConfig(model="auto", auto_model_allowlist=["compat:deepseek-flash"]),
        openai_compatible=OpenAICompatibleConfig(enabled=True, preset="custom"),
    )
    tool = _spawn(cfg)
    for text in (tool["description"], tool["input_schema"]["properties"]["model"]["description"]):
        assert "catalogue model-name fallback (provider unconfirmed)" in text
    cfg.openai_compatible.model_profiles["deepseek-v4-flash"].selection_hint = "short reports"
    tool = _spawn(cfg)
    for text in (tool["description"], tool["input_schema"]["properties"]["model"]["description"]):
        assert "profile operator hint: short reports" in text
        assert "catalogue model-name fallback" not in text
