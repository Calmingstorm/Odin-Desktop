"""Odin 4.41.0's tests/test_search_output_capture.py:
the case his 4.37.0 to 4.41.0 changed (a history time is UTC and says so).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from src.discord.background_task import _execute_tool_captured
from src.discord.native_tools.knowledge import KnowledgeTools
from src.tools.output_delivery import deliver


async def test_short_history_has_location_and_background_format_is_unchanged():
    sessions = SimpleNamespace(search_history=AsyncMock(return_value=[
        {"timestamp": 1700000000, "type": "user", "content": "short\ntext"},
    ]))
    tools = KnowledgeTools(
        sessions=sessions, get_knowledge_store=lambda: None, embedder=object(), audit=None
    )
    output = await tools._handle_search_history({"query": "q"})
    assert output == ("**Found 1 result(s) for 'q':**\n[2023-11-14 22:13 UTC] "
                      "[Unknown channel (id: unknown)] (user): short text")
    assert isinstance(output, str) and not output.recovery_required
    assert deliver(output) == output
    store = SimpleNamespace(search_hybrid=AsyncMock(return_value=[
        {"source": "doc.md", "score": 0.5, "content": "short\ntext"},
    ]))
    background = await _execute_tool_captured(
        "search_knowledge", {"query": "q"}, MagicMock(), MagicMock(),
        store, object(), "requester",
    )
    assert background == "[doc.md] (score: 0.5): short\ntext"
    assert isinstance(background, str) and not background.recovery_required
    assert deliver(background) == background
