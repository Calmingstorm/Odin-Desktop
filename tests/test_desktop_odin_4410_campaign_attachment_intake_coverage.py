"""Odin 4.41.0's tests/test_campaign_attachment_intake_coverage.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from pathlib import Path

from src.discord.attachments import AttachmentProcessor


def test_archive_preview_read_error_does_not_hide_readable_member(tmp_path, monkeypatch):
    processor = AttachmentProcessor(temp_dir=str(tmp_path))
    bad, good = tmp_path / "a.txt", tmp_path / "b.txt"
    bad.write_text("unreadable")
    good.write_text("preserved")
    original = Path.read_bytes

    def read(path, *args, **kwargs):
        if path == bad:
            raise PermissionError("unreadable member")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", read)
    preview = processor._preview_archive_files(tmp_path)
    assert "preserved" in preview and "unreadable" not in preview
