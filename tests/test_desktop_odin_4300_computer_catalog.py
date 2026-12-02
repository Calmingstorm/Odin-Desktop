"""Default-off catalogue and privacy contracts use no GUI or running service."""

import hashlib
import json
from types import SimpleNamespace

from src.discord.tool_catalog import ToolCatalog
from src.tools.defs.computer import computer_definitions


def test_dynamic_computer_definition_parity():
    # Static tool parity deliberately excludes these dynamically registered tools.
    # Pin their complete schemas/descriptions separately, including release limits.
    expected = {
        "computer_session": "ab9debdf4a7ca905",
        "computer_observe": "ebe1f7f46cf44d8f",
        "computer_act": "9964758dbe6db3df",
    }
    assert {
        tool["name"]: hashlib.sha256(
            json.dumps(tool, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:16]
        for tool in computer_definitions()
    } == expected


def catalog(config, skills=(), mcp=()):
    return ToolCatalog(
        get_config=lambda: config,
        skill_manager=SimpleNamespace(get_tool_definitions=lambda: list(skills)),
        get_mcp_definitions=lambda: list(mcp),
    )


