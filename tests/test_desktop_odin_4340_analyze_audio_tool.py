"""Odin 4.33.0's analyze_audio dispatch cases (tests/test_analyze_audio_tool.py), on Desktop terms.

Desktop's executor dispatches a built-in only through its readiness policy (BuiltinToolPolicy) and
fails closed without one, and Desktop's Config has no discord section. These are Odin's own cases
with just those two seams supplied: an executor whose policy reports analyze_audio ready, and the
Config Desktop builds. The rest of Odin's file runs unchanged under its own name.
"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import tests.test_analyze_audio_tool as odin
from src.config.schema import Config, ToolsConfig
from src.discord.tool_catalog import ToolCatalog
from src.tools.builtin_policy import BuiltinToolPolicy
from src.tools.registry import get_tool_definitions
from tests.test_analyze_audio_tool import *  # noqa: F403 - Odin's cases, helpers and fixtures

pytestmark = pytest.mark.usefixtures("audio_worker_available")

# The cases that dispatch through the executor or build Odin's Config, run here instead. Four of
# them assert only a refusal (invalid arguments, bad responses, safe errors, scoped errors), which
# Odin's bare executor would give for the wrong reason on Desktop (not ready), so they run here too.
ADAPTED = {
    "test_invalid_arguments_fail_before_io",
    "test_url_bad_response",
    "test_url_safe_errors_do_not_echo_source",
    "test_scoped_errors_and_live_gate_after_read",
    "test_stale_or_unauthorized_dispatch_fails_before_io",
    "test_https_returns_receipt_and_typed_evidence",
    "test_filled_strict_arguments_reach_handler",
    "test_omitted_extract_audio_ignores_filled_track",
    "test_scoped_clip_and_retained_reads",
    "test_host_uses_requester_lease_and_live_host_scope",
}
for _name in [name for name in dir() if name.startswith("test_") and name not in ADAPTED]:
    del globals()[_name]


@pytest.fixture
def executor():
    executor = odin.ToolExecutor(config=ToolsConfig())
    executor.audio_provider = lambda: "codex"
    executor._builtin_policy = BuiltinToolPolicy(
        lambda: SimpleNamespace(tools=executor.config), lambda: {"analyze_audio": True})
    return executor


def test_catalog_live_gate_and_reservation_even_with_warm_cache():
    # Odin's case, with Desktop's Config (no discord section) and the readiness Desktop's catalog
    # always supplies (a bare catalog publishes no unready built-in).
    config = Config()
    get_route = Mock(return_value="compat")
    collision = {"name": odin.TOOL, "description": "shadow"}
    catalog = ToolCatalog(
        get_config=lambda: config,
        skill_manager=Mock(get_tool_definitions=Mock(return_value=[collision])),
        get_mcp_definitions=lambda: [collision], get_audio_provider=get_route,
        get_builtin_definitions=lambda: get_tool_definitions(readiness={odin.TOOL: True}),
    )

    def entries():
        return [tool for tool in catalog.merged_definitions() if tool["name"] == odin.TOOL]

    assert entries() == [] and odin.TOOL in catalog.backend_hidden_names()
    get_route.return_value = "codex"
    assert len(entries()) == 1 and entries()[0] != collision
    assert odin.TOOL not in catalog.backend_hidden_names()
    with odin.bind(odin.audio.consumer_provider, "compat"):
        assert entries() == []
    assert len(entries()) == 1
    get_route.return_value = None
    assert entries() == []
    get_route.return_value = "codex"
    config.tools.disabled_tools = [odin.TOOL]
    catalog.invalidate()
    assert entries() == []
