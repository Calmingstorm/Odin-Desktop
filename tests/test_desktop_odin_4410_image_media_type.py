"""fetch_url and analyze_image agree on what is an image, however its type is written (#905).

Desktop's image tool answers its owner's own message.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.discord.native_tools.media import MediaTools
from src.tools.safe_fetch import SafeFetchResponse
from src.tools.web import fetch_url

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
URL = "https://example.com/chart.png"


def media_tools():
    tools = MediaTools.__new__(MediaTools)
    tools.tool_executor = SimpleNamespace()
    return tools


@pytest.mark.parametrize("kind", ["image/png", "Image/PNG", "IMAGE/png; name=chart.png"])
async def test_analyze_accepts_the_image_fetch_url_recommends(kind):
    response = SafeFetchResponse(200, {}, PNG, kind, URL, "OK")
    with patch("src.tools.safe_fetch.safe_fetch", AsyncMock(return_value=response)):
        assert "analyze_image" in await fetch_url(URL)
        result = await media_tools()._handle_analyze_image(
            SimpleNamespace(owner_id="owner"), {"url": URL})
    assert isinstance(result, dict)
    assert result["__image_block__"]["source"]["media_type"] == "image/png"


async def test_text_is_still_not_an_image():
    response = SafeFetchResponse(200, {}, b"<html>", "Text/HTML; charset=utf-8", URL, "OK")
    with patch("src.tools.safe_fetch.safe_fetch", AsyncMock(return_value=response)):
        result = await media_tools()._handle_analyze_image(
            SimpleNamespace(owner_id="owner"), {"url": URL})
    assert "does not point to an image" in result
