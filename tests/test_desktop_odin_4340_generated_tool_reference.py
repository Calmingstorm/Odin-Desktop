"""Public tool reference drift, completeness, escaping and offline CLI pins."""

from __future__ import annotations

from scripts.docs.generate_tool_reference import (
    description_html,
    generate,
    property_rows,
)


def test_agent_only_tool_is_rendered_after_the_static_catalog():
    from src.tools.defs.agent_only import agent_only_definitions

    text = generate()
    static, agent_only = text.split("\n## agent_only\n", 1)
    assert "### report_to_parent" not in static
    assert "**Agent-only built-in outside this static catalog:**" in static
    for tool in agent_only_definitions():
        section = agent_only.split(f"### {tool['name']}\n", 1)[1]
        assert description_html(tool["description"]) in section
        assert "\n".join(property_rows(tool["input_schema"])) in section


