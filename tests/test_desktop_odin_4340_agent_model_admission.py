"""Model-axis admission and trusted schedule regressions at the real handler."""

from types import SimpleNamespace

from src.tools.agent_tool_policy import apply_agent_axis_policy
from src.tools.defs.agents import TOOLS_SECTION
from tests.test_native_agents_tasks import _cfg, _fake_gateway, _tools


def setup(axis="auto", allowlist=None):
    cfg = _cfg()
    cfg.agents.model = axis
    cfg.agents.auto_model_allowlist = allowlist or []
    cfg.openai_codex = SimpleNamespace(
        enabled=True, model="gpt-5.6-sol", agent_model="gpt-5.6-sol",
        agent_reasoning_effort="auto", reasoning_effort="high",
    )
    cfg.llm_provider = SimpleNamespace(model="gpt-5.6-terra")
    client = SimpleNamespace(model="gpt-5.6-sol", reasoning_effort="high")
    tools = _tools(get_config=lambda: cfg, llm_gateway=_fake_gateway(client))
    tools._agent_manager.spawn.return_value = "admitted"
    tools._agent_manager._agents = {}
    return cfg, tools


def test_empty_allowlist_keeps_default_auto_candidates():
    cfg, _ = setup()
    schema = apply_agent_axis_policy(TOOLS_SECTION, cfg)[0]["input_schema"]
    assert len(schema["properties"]["model"]["enum"]) == 11
    choices = schema["properties"]["model"]["enum"]
    assert choices[:3] == ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol"]
    assert choices.index("gpt-6-astra") < choices.index("gpt-6.1-sol") < choices.index("gpt-6-sol")
    terra = choices.index("gpt-6.1-terra")
    assert choices.index("gpt-6.1-sol") < terra < choices.index("gpt-6-sol")
    assert "model" in schema["required"]
    assert "Omit" not in schema["properties"]["model"]["description"]


