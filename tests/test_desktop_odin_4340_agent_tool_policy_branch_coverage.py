"""Focused coverage for the small policy branches added in this campaign."""

from types import SimpleNamespace

from src.tools.agent_tool_policy import (
    agent_allowlist_entries,
)


def test_agent_allowlist_entries_returns_legacy_defaults_as_a_list():
    config = SimpleNamespace(agents=SimpleNamespace(auto_model_allowlist=[]))

    entries = agent_allowlist_entries(config)

    assert entries == [
        "gpt-6.3-astra",
        "gpt-6.2-astra",
        "gpt-6.2-sol",
        "gpt-6-astra",
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gpt-6-sol",
        "gpt-6-luna",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
    ]
    assert isinstance(entries, list)


