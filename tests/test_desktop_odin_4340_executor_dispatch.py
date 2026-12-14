"""Odin 4.33.0's executor routing (PR #835) on Desktop: analyze_audio reaches the executor.

The frozen dispatch corpus (tests/characterization/test_executor_dispatch_parity.py) predates
analyze_audio, so its handler-table case is retired there; this is that case's 4.33.0 form.
"""
from src.config.schema import ToolsConfig
from src.tools.executor import EXECUTOR_HANDLERS, ToolExecutor
from tests.characterization.test_executor_dispatch_parity import EXECUTOR_ROUTED


def test_table_keys_match_executor_routed_with_analyze_audio():
    assert "analyze_audio" not in EXECUTOR_ROUTED
    assert set(EXECUTOR_HANDLERS) == set(EXECUTOR_ROUTED) | {"analyze_audio"}


def test_analyze_audio_resolves_a_handler():
    handler = ToolExecutor(config=ToolsConfig())._resolve_handler("analyze_audio")
    assert callable(handler)
