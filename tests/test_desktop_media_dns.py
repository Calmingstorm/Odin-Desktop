"""Screenshot DNS validation stays off the event loop, including before refusal."""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.discord.native_tools.media import _DELIVERY_UNAVAILABLE, MediaTools
from src.tools import browser
from src.tools.execution_outcome import ToolFailure


@pytest.mark.parametrize("available", [False, True])
async def test_screenshot_validation_runs_off_loop_before_publication(monkeypatch, available):
    manager = SimpleNamespace(allowed_urls=["example.org"], new_page=Mock())
    tools = MediaTools(get_config=Mock(), browser_manager=manager, tool_executor=None)
    monkeypatch.setattr(tools, "_delivery_available", lambda: available)
    loop_thread = threading.get_ident()
    checks = []

    def validate(url, *, allowed_urls):
        checks.append((url, allowed_urls, threading.get_ident()))
        if url.endswith("/blocked"):
            raise ValueError("blocked by policy")

    monkeypatch.setattr(browser, "_validate_url", validate)
    url = "https://example.org/blocked"
    result = await tools._handle_browser_screenshot(None, {"url": url})
    assert isinstance(result, ToolFailure) and "blocked by policy" in result
    [(checked, allowed, thread)] = checks
    assert (checked, allowed) == (url, manager.allowed_urls) and thread != loop_thread
    if not available:
        result = await tools._handle_browser_screenshot(None, {"url": "https://example.org"})
        assert result == _DELIVERY_UNAVAILABLE and len(checks) == 2
    manager.new_page.assert_not_called()
