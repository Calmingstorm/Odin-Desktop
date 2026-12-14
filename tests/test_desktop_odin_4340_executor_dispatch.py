"""Odin 4.33.0's executor routing (PR #835) on Desktop: analyze_audio reaches the executor.

The frozen dispatch corpus (tests/characterization/test_executor_dispatch_parity.py) predates
analyze_audio, so its handler-table case is retired there; this is that case's 4.33.0 form.
"""
from types import SimpleNamespace

import pytest

from src.config.schema import ToolsConfig
from src.tools import ToolResult
from src.tools.builtin_policy import BuiltinToolPolicy
from src.tools.executor import EXECUTOR_HANDLERS, ToolExecutor
from src.tools.handlers import audio_source
from src.tools.hosts import HostForceRevokedError
from tests.characterization.test_executor_dispatch_parity import EXECUTOR_ROUTED


def _ready_executor(*names):
    # Desktop's executor dispatches a built-in only through its readiness policy.
    executor = ToolExecutor(config=ToolsConfig())
    executor.audio_provider = lambda: "codex"
    executor._builtin_policy = BuiltinToolPolicy(
        lambda: SimpleNamespace(tools=executor.config), lambda: dict.fromkeys(names, True))
    return executor


def test_table_keys_match_executor_routed_with_analyze_audio():
    assert "analyze_audio" not in EXECUTOR_ROUTED
    assert set(EXECUTOR_HANDLERS) == set(EXECUTOR_ROUTED) | {"analyze_audio"}


def test_analyze_audio_resolves_a_handler():
    handler = ToolExecutor(config=ToolsConfig())._resolve_handler("analyze_audio")
    assert callable(handler)


async def test_only_analyze_audio_may_return_a_structured_result(monkeypatch):
    # Odin 4.33.0: typed audio evidence passes through for analyze_audio alone; any other
    # handler that returns one is a failure, never rendered as a success.
    executor = _ready_executor("web_search")

    async def structured(*_args, **_kwargs):
        return ToolResult(output="typed", ok=True, tool_name="web_search")

    monkeypatch.setattr(executor, "_resolve_handler", lambda _name: structured)
    result = await executor.execute("web_search", {"query": "weather"}, user_id="caller")
    assert "Unexpected structured tool result." in str(result)
    assert not getattr(result, "ok", False)


@pytest.mark.usefixtures("audio_worker_available")  # routing, not this host's audio sandbox
async def test_a_revoked_audio_host_reads_as_revoked_not_as_unavailable(monkeypatch):
    executor = _ready_executor("analyze_audio")

    async def revoked(*_args, **_kwargs):
        raise HostForceRevokedError("media")

    monkeypatch.setattr(audio_source, "prepare_audio", revoked)
    result = await executor.execute(
        "analyze_audio", {"host": "media", "path": "/clips/a.wav"}, user_id="caller")
    assert not result.ok and result.error == "host_force_revoked"
    assert result.output == "Managed audio host access was revoked."

