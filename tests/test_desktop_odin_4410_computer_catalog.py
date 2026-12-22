"""Odin 4.41.0's tests/test_computer_catalog.py: the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's configuration has no Discord section.
"""

from types import SimpleNamespace

from src.config.schema import Config
from src.discord.tool_catalog import ToolCatalog


def test_attached_x11_catalog_exposes_desktop_choices_only_at_single_action_boundary():
    config = Config()
    config.computer.enabled = True
    config.computer.environment = "existing_session"
    config.computer.platform = "x11"
    tools = {tool["name"]: tool for tool in catalog(config).merged_definitions()}
    assert "detail" in tools["computer_observe"]["input_schema"]["properties"]
    observe = tools["computer_observe"]["input_schema"]
    preference = observe["properties"]["image_detail"]
    assert preference["enum"] == ["auto", "high"]
    assert "image_detail" not in observe["required"]
    assert "more tokens" in preference["description"]
    action = tools["computer_act"]
    assert "never retry a launch" in action["description"]
    assert "intermediate points and duration" in action["description"]
    assert "toolkit's drag threshold" in action["description"]
    props = action["input_schema"]["properties"]
    assert "window_choice" in props
    choices = {"activate_window", "open_app"}
    assert choices <= set(props["operation"]["enum"])
    assert choices.isdisjoint(props["steps"]["items"]["properties"]["operation"]["enum"])


def catalog(config, skills=(), mcp=()):
    return ToolCatalog(
        get_config=lambda: config,
        skill_manager=SimpleNamespace(get_tool_definitions=lambda: list(skills)),
        get_mcp_definitions=lambda: list(mcp),
    )
