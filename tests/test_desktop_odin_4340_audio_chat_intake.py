"""Odin 4.33.0 (PR #835) on Desktop: audio and video attachments at the attachment processor.

Odin's tests/test_audio_chat_intake.py imports his Discord library and builds his bot and web chat,
which Desktop does not ship, so the file is not copied. Its processor-level cases run here, as Odin
wrote them; two that enter through Odin's Discord intake helper (process_message_attachments) call
the processor it wraps instead, with the same arguments. Desktop's own request path (voice notes,
receipts, the voice-only failure) is tested in tests/test_desktop_audio_requests.py. Three small
Desktop cases cover what Odin proves only through those surfaces: a retained video's receipt, the
receipt's sent/deferred states and the voice flag reader.
"""
import hashlib
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.audio import AudioEvidence
from src.audio import store as clips
from src.audio.prepare import Prepared
from src.discord.attachments import (
    AttachmentProcessor,
    AudioAttachmentReceipt,
    ChatAudioIntake,
    SavedAttachment,
    is_voice_note,
)
from src.discord.intake_pipeline import with_current_media
from src.tools.safe_fetch import ResponseTooLargeError

SYNTHETIC = b"RIFF\x00\x00\x00\x00WAVE-marked synthetic input"
pytestmark = pytest.mark.usefixtures("audio_worker_available")


def attachment(name, mime=None, data=SYNTHETIC, **details):
    return SimpleNamespace(filename=name, content_type=mime, size=len(data),
                           read=AsyncMock(return_value=data), **details)


def assert_saved(result, att, data):
    """Pin the ordinary binary receipt, metadata and original bytes, independent of listening."""
    (saved,) = result.saved_files
    digest = hashlib.sha256(data).hexdigest()
    assert Path(saved.path).read_bytes() == data
    assert saved == SavedAttachment(att.filename, saved.path, att.size, digest, att.content_type)
    line = (f"[Attachment saved: `{saved.path}` ({att.content_type or 'binary'}, "
            f"{att.size:,} bytes, SHA256: `{digest[:16]}...`)]")
    assert result.inline_text.split("\n\n")[0] == line
    return line


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def test_public_receipt_omits_continuation_for_frame_aligned_end():
    part = Prepared(b"synthetic", "audio/mpeg", 0.0, 0.985, 1.0, "mp3 stream copy")
    item = AudioEvidence(part, "covered to 1s within one frame", delivered=True)
    public = AudioAttachmentReceipt(0, "test.mp3", item).public()
    assert public["status"] == "sent" and public["end_s"] == 0.985
    assert "deferred_start_s" not in public


@pytest.fixture
def upload(monkeypatch):
    async def synthetic(data, *, filename, index, user_id, **kwargs):
        if data == b"broken":
            raise ValueError("That recording is not playable.")
        part = Prepared(data, "audio/wav", 0.0, 1.25, 2.0, "synthetic", deferred=True)
        receipt = f"[Audio: {filename}; source item {index}; 0–1.25s of 2s; clip=test-{index}]"
        item = AudioEvidence(part, receipt, owner=user_id)
        return {"type": "audio", "audio": item, "text": receipt}

    mock = AsyncMock(side_effect=synthetic)
    monkeypatch.setattr("src.audio.upload", mock)
    return mock


@pytest.mark.parametrize(("data", "mime"), [
    (SYNTHETIC, "audio/wav"), (b"OggS" + b"0" * 20 + b"OpusHead", "audio/ogg"),
    (b"fLaC1234", "audio/flac"), (b"ID3" + b"0" * 10, "audio/mpeg"),
    (b"FORM1234AIFF", "audio/aiff"), (b"1234ftypM4A ", "audio/mp4"),
])
async def test_generic_file_is_saved_and_sniffed_from_one_read(data, mime, tmp_path, upload):
    att = attachment("../odd name.bin", "application/octet-stream", data)
    result = await AttachmentProcessor(temp_dir=str(tmp_path)).process(
        [att], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    att.read.assert_awaited_once()
    assert upload.await_args.args == (data,)
    assert upload.await_args.kwargs["filename"] == "odd_name.bin"
    assert upload.await_args.kwargs["media_type"] == mime
    assert [block["type"] for block in result.media_blocks] == ["audio"]
    line = assert_saved(result, att, data)
    assert not result.retained_content
    assert result.inline_text == line + "\n\n" + result.media_blocks[0]["text"]
    assert str(data) not in result.inline_text


async def test_enabled_listener_leaves_non_audio_binary_handling_unchanged(tmp_path, upload):
    data = b"not a recording"
    att = attachment("unknown.bin", None, data)
    result = await AttachmentProcessor(temp_dir=str(tmp_path)).process(
        [att], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    att.read.assert_awaited_once_with()
    assert result.inline_text == assert_saved(result, att, data)
    assert not result.media_blocks and not result.audio_receipts
    upload.assert_not_awaited()


async def test_workspace_failure_does_not_discard_the_listening_result(tmp_path, upload):
    processor = AttachmentProcessor(temp_dir=str(tmp_path))
    processor._save = Mock(side_effect=OSError("disk full"))
    att = attachment("song.mp3", "audio/mpeg")
    result = await processor.process(
        [att], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    att.read.assert_awaited_once_with()
    upload.assert_awaited_once()
    assert not result.saved_files
    assert "[Attachment: song.mp3 (failed: disk full)]" in result.inline_text
    assert "clip=test-0" in result.inline_text and len(result.media_blocks) == 1


async def test_disguised_binary_stream_exceeds_limit_before_sniffing(tmp_path, upload):
    att = attachment("unknown.bin", "application/octet-stream")
    att.read.side_effect = ResponseTooLargeError("private link")
    result = await AttachmentProcessor(temp_dir=str(tmp_path)).process(
        [att], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    assert "exceeds 50 MiB" in result.inline_text and "private link" not in result.inline_text
    assert not result.media_blocks and not result.saved_files
    upload.assert_not_awaited()


@pytest.fixture
def clip_store(tmp_path, monkeypatch):
    monkeypatch.setattr(clips, "_store", None)
    monkeypatch.setattr(clips, "_live_retention", None)
    clips.configure_audio_store(tmp_path)


@pytest.mark.parametrize("failure", ["declared", "actual", "download", "read", "store"])
async def test_video_retention_failure_preserves_every_downloaded_file(
    failure, tmp_path, monkeypatch, upload,
):
    data = b"synthetic video payload"
    att = attachment("../another sample.mp4", "video/mp4", data)
    monkeypatch.setattr("src.discord.attachments.MAX_CHAT_AUDIO_BYTES", len(data) - 1)
    if failure != "declared":
        att.size = 1
    if failure == "download":
        att.read.side_effect = ResponseTooLargeError("private signed link")
    if failure == "read":
        att.read.side_effect = OSError("private signed link")
    if failure == "store":
        monkeypatch.setattr("src.discord.attachments.MAX_CHAT_AUDIO_BYTES", len(data))

    def store(*args, **kwargs):
        assert failure == "store"
        raise OSError("private storage path")

    monkeypatch.setattr(clips, "store_clip", store)
    proc = AttachmentProcessor(temp_dir=str(tmp_path / "workspaces"))
    result = await proc.process(
        [att], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    att.read.assert_awaited_once_with()
    assert result.video_failures == {0}
    assert "[Video: another_sample.mp4; sound not extracted;" in result.inline_text
    oversized = failure in {"declared", "actual", "download"}
    assert ("exceeds 50 MiB" in result.inline_text) == oversized
    assert ("Could not read the attachment." in result.inline_text) == (failure == "read")
    assert "clip=" not in result.inline_text and "private" not in result.inline_text
    assert not result.media_blocks and not result.retained_content
    if failure in {"download", "read"}:
        assert not result.saved_files and not (tmp_path / "workspaces").exists()
    else:
        assert_saved(result, att, data)
    upload.assert_not_awaited()


@pytest.mark.parametrize(("name", "mime"), [("audio.webm", "audio/webm"), ("song.mp3", None)])
async def test_enabled_audio_adds_clip_to_ordinary_saved_file(name, mime, tmp_path, upload):
    proc = AttachmentProcessor(temp_dir=str(tmp_path))
    recording = attachment(name, mime)
    result = await proc.process(
        [recording], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    assert [block["type"] for block in result.media_blocks] == ["audio"]
    line = assert_saved(result, recording, SYNTHETIC)
    assert result.inline_text == line + "\n\n" + result.media_blocks[0]["text"]
    assert "clip=test-0" in result.inline_text and not result.video_failures
    recording.read.assert_awaited_once_with()
    upload.assert_awaited_once()


def test_projected_history_matches_exact_message_id_not_matching_text_or_last_user():
    # Odin's case builds these rows through his SessionManager, which keeps message ids;
    # Desktop's keeps none (its request path hands media to the loop directly), so the rows
    # here are the ones Odin's history projects for that case.
    history = [
        {"role": "user", "content": "same text", "message_id": "other"},
        {"role": "user", "content": "same text", "message_id": "current"},
        {"role": "user", "content": "newer text", "message_id": "newer"},
    ]
    blocks = [{"type": "audio"}]
    projected = with_current_media(history, "current", "fallback", blocks)
    assert [row["content"] for row in projected[:2]] == ["same text", "newer text"]
    assert projected[-1]["content"][-1]["text"] == "same text"
    assert with_current_media(history[:1], "absent", "fallback", blocks)[-1]["content"][-1] == {
        "type": "text", "text": "fallback",
    }
    assert with_current_media(history, "current", "fallback", []) is history


# Desktop cases for what Odin proves through his bot and web surfaces.

async def test_a_retained_video_names_its_clip_for_later_extraction(tmp_path, clip_store, upload):
    data = b"synthetic video payload"
    att = attachment("../clip one.mp4", "video/mp4", data)
    result = await AttachmentProcessor(temp_dir=str(tmp_path / "workspaces")).process(
        [att], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    match = re.search(
        r"\[Video: clip_one\.mp4; sound not extracted; analyze_audio clip=(\S+) "
        r"extract_audio=true\]", result.inline_text)
    assert match and not result.video_failures and not result.media_blocks
    assert_saved(result, att, data)
    upload.assert_not_awaited()  # its sound is extracted only when asked


async def test_a_video_known_only_by_its_extension_is_retained_as_a_generic_file(
    tmp_path, clip_store, upload, monkeypatch,
):
    stored = []
    real = clips.store_clip

    def store(*args, **kwargs):
        stored.append(kwargs["media_type"])
        return real(*args, **kwargs)

    monkeypatch.setattr(clips, "store_clip", store)
    att = attachment("screen.mov", "application/octet-stream", b"synthetic video payload")
    result = await AttachmentProcessor(temp_dir=str(tmp_path / "workspaces")).process(
        [att], "room", "workspace", audio=ChatAudioIntake(True, "caller", "", "message"),
    )
    assert stored == ["application/octet-stream"]
    assert "[Video: screen.mov; sound not extracted; analyze_audio clip=" in result.inline_text
    upload.assert_not_awaited()


def test_a_receipt_reports_sent_with_its_continuation_or_deferred():
    part = Prepared(b"synthetic", "audio/wav", 0.0, 1.25, 2.0, "synthetic", deferred=True)
    sent = AudioAttachmentReceipt(0, "a.wav", AudioEvidence(part, "[Audio: a.wav]",
                                                            delivered=True)).public()
    assert sent["status"] == "sent" and sent["deferred_start_s"] == 1.25
    waiting = AudioAttachmentReceipt(1, "b.wav", AudioEvidence(
        part, "[Audio: b.wav]", observation="[Audio deferred: b.wav; listen later]")).public()
    assert waiting["status"] == "deferred" and "deferred_start_s" not in waiting


def test_the_voice_flag_is_read_only_when_it_is_exactly_true():
    assert is_voice_note(SimpleNamespace(flags=SimpleNamespace(voice=True)))
    assert not is_voice_note(SimpleNamespace(flags=SimpleNamespace(voice=1)))
    assert not is_voice_note(SimpleNamespace())
