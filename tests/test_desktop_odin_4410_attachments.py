"""Odin 4.41.0's tests/test_attachments.py:
the cases his 4.37.0 to 4.41.0 changed or added.

A file over its limit used to be dropped with a note. It is now kept as a saved file.
"""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from src.discord.attachments import AttachmentProcessor, AttachmentResult
from tests.test_attachments import _mock_attachment


class TestImageHandler:
    @pytest.mark.asyncio
    async def test_size_limit(self, tmp_path):
        p = AttachmentProcessor(temp_dir=str(tmp_path), image_max_bytes=10)
        parts: list = []
        result = AttachmentResult()
        await p._handle_image(_mock_attachment("big.png", 999, "image/png"),
                              ".png", "c", "m", parts, result)
        assert "[Image: big.png" in parts[0] and "limit for showing it directly" in parts[0]
        assert Path(result.saved_files[0].path).read_bytes() == b"test content"
        assert not result.image_blocks

    @pytest.mark.asyncio
    async def test_jpg_alias(self, tmp_path):
        p = AttachmentProcessor(temp_dir=str(tmp_path))
        r = AttachmentResult()
        await p._handle_image(_mock_attachment("x.jpg", 5, "image/jpg", b"rawjpg"),
                              ".jpg", "c", "m", [], r)
        assert r.image_blocks[0]["source"]["media_type"] == "image/jpeg"

    @pytest.mark.asyncio
    async def test_read_failure(self, tmp_path):
        p = AttachmentProcessor(temp_dir=str(tmp_path))
        att = _mock_attachment("x.png", 5, "image/png")
        att.read = AsyncMock(side_effect=RuntimeError("net"))
        parts: list = []
        await p._handle_image(att, ".png", "c", "m", parts, AttachmentResult())
        assert "failed" in parts[0]


class TestPdfHandler:
    @pytest.mark.asyncio
    async def test_size_limit(self, tmp_path):
        p = AttachmentProcessor(temp_dir=str(tmp_path), pdf_max_bytes=10)
        parts: list = []
        result = AttachmentResult()
        await p._handle_pdf(_mock_attachment("big.pdf", 999), "c", "m", parts, result)
        assert "[PDF: big.pdf" in parts[0] and "limit for reading it directly" in parts[0]
        assert Path(result.saved_files[0].path).read_bytes() == b"test content"


class TestArchiveExtended:
    @pytest.mark.asyncio
    async def test_archive_size_limit(self, tmp_path):
        p = AttachmentProcessor(temp_dir=str(tmp_path), archive_max_bytes=5)
        parts: list = []
        result = AttachmentResult()
        await p._handle_archive(_mock_attachment("a.zip", 999), "c", "m", parts, result)
        assert "[Archive: a.zip" in parts[0] and "limit for unpacking it directly" in parts[0]
        assert Path(result.saved_files[0].path).read_bytes() == b"test content"
        assert not list(tmp_path.rglob("*.extracted"))
