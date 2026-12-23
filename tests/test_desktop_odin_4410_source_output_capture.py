"""Odin 4.41.0's tests/test_source_output_capture.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.tools import browser
from src.tools.result_capture import result_capture


def _evidence() -> str:
    return "\n".join(f"line-{i:04}: " + "é漢" * 40 for i in range(500))


def _browser_manager(full, mode):
    page = SimpleNamespace(
        goto=AsyncMock(), title=AsyncMock(return_value="Fixture"),
        inner_text=AsyncMock(return_value=full), url="https://example.com",
        evaluate=AsyncMock(side_effect=([["heading"], [full]], 1) if mode == "table" else None),
    )
    if mode == "evaluate":
        page.evaluate = AsyncMock(return_value={"evidence": full})

    @asynccontextmanager
    async def new_page():
        yield page

    return SimpleNamespace(new_page=new_page, allowed_urls=[]), page


@pytest.mark.parametrize("mode", ["page", "table", "evaluate"])
async def test_browser_sources_preserve_middle(monkeypatch, tmp_path, mode):
    full = _evidence()
    manager, page = _browser_manager(full, mode)
    handler = getattr(browser, f"handle_browser_{'read_' if mode != 'evaluate' else ''}{mode}")
    with result_capture():
        output = await handler(manager, {"url": "https://example.com", "expression": "fixture"})
    if mode == "evaluate":
        assert json.loads(output) == {"evidence": full}
    elif mode == "table":
        # A markdown table cell holds one line: its line breaks become spaces (#806).
        assert " ".join(full.splitlines()) in output
    else:
        assert full in output
    assert "truncated" not in output
    from tests.test_source_output_delivery import assert_retained_roundtrip

    assert_retained_roundtrip(output, tmp_path, f"browser_{mode}")
    assert page.goto.await_count == 1
