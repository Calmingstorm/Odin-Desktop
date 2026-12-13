"""Audio through Desktop's own request path: voice notes, audio receipts and the voice-only failure.

A real core, a real upload and submission over IPC, and the real attachment intake; only the
listening side is a fake (src.audio.evidence: no FFmpeg, no provider audio), and the serving
provider's audio route is switched by test (src.audio.enabled_async).
"""
from __future__ import annotations

import os

import pytest

from src import audio
from src.audio.prepare import Prepared
from tests.test_desktop_attachment_knowledge import upload
from tests.test_desktop_core_lifecycle import connect, profile, request
from tests.test_desktop_request_core import Provider, service, settled

VOICE = b"\x1aE\xdf\xa3 stand-in recorder webm"


class Listening:
    """src.audio.evidence's stand-in: records what intake asked for."""

    def __init__(self):
        self.calls = []

    async def __call__(self, data, *, filename="", media_type="", voice=False, owner="",
                       question="", extract_audio=False, **_rest):
        self.calls.append({"filename": filename, "media_type": media_type, "voice": voice,
                           "owner": owner, "question": question})
        prepared = Prepared(data, "audio/webm", 0.0, 1.5, 1.5, "unchanged")
        return audio.AudioEvidence(prepared, f"[Audio: {filename}; 1.5 s]", question=question,
                                   voice=voice, owner=owner)


async def run_core(tmp_path, steps):
    paths, socket_path, token_file = profile(tmp_path)
    provider = Provider()
    core = service(paths, socket_path, token_file, provider)
    read_fd, write_fd = os.pipe()
    writer = None
    try:
        await core.start(read_fd)
        reader, writer, _ = await connect(socket_path)
        created = await request(reader, writer, "conversations.create", {})
        cid = created["result"]["conversation"]["id"]
        return await steps(core, provider, reader, writer, cid)
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await core.close()
        os.close(read_fd)
        os.close(write_fd)


def receipts(core, request_id):
    return [frame["payload"] for frame in core.events.between(0)
            if frame["type"] == "request.audio_receipts"
            and frame["payload"]["request_id"] == request_id]


def state(core, request_id):
    return core.store.connection.execute(
        "SELECT state,attachments FROM desktop_requests WHERE request_id=?",
        (request_id,)).fetchone()


async def replies(reader, writer, cid, role="assistant"):
    snapshot = await request(reader, writer, "conversation.snapshot", {"conversation_id": cid})
    return [item["text"] for item in snapshot["result"]["messages"]["items"]
            if item["role"] == role]


@pytest.mark.asyncio
async def test_without_a_listening_provider_a_voice_note_goes_as_a_file_as_in_odin(tmp_path):
    # The test provider serves no audio route: Odin's intake then takes audio as an ordinary file.
    async def steps(core, provider, reader, writer, cid):
        ref = await upload(reader, writer, cid, "Voice note.webm", VOICE, mime="audio/webm")
        sent = await request(reader, writer, "submission.send", {
            "client_submission_id": "voice-alone", "conversation_id": cid, "text": "",
            "attachments": [{"ref": ref, "add_to_knowledge": False, "voice_note": True}]})
        assert sent["ok"], sent
        await settled(core)
        rid = sent["result"]["request_id"]
        assert state(core, rid)["state"] == "completed" and provider.calls == 1
        assert receipts(core, rid) == []
    await run_core(tmp_path, steps)


@pytest.mark.asyncio
async def test_a_voice_note_alone_that_cannot_be_heard_is_answered_plainly(tmp_path, monkeypatch):
    async def available(_client=None):
        return True

    async def damaged(*_args, **_kwargs):
        raise ValueError("Audio is unsupported, damaged, encrypted, or exceeded worker limits.")

    monkeypatch.setattr(audio, "enabled_async", available)
    monkeypatch.setattr(audio, "evidence", damaged)

    async def steps(core, provider, reader, writer, cid):
        ref = await upload(reader, writer, cid, "Voice note.webm", VOICE, mime="audio/webm")
        sent = await request(reader, writer, "submission.send", {
            "client_submission_id": "voice-damaged", "conversation_id": cid, "text": "",
            "attachments": [{"ref": ref, "add_to_knowledge": False, "voice_note": True}]})
        assert sent["ok"], sent
        await settled(core)
        rid = sent["result"]["request_id"]
        assert state(core, rid)["state"] == "failed"
        assert provider.calls == 0  # nothing to act on: no turn
        # Desktop shows a pre-reply failure as a notice, as its other request failures.
        assert await replies(reader, writer, cid) == []
        (notice,) = await replies(reader, writer, cid, role="notice")
        assert notice.startswith("Could not process the audio.") and "damaged" in notice
        (event,) = receipts(core, rid)
        (receipt,) = event["receipts"]
        assert receipt["status"] == "unavailable" and receipt["index"] == 0
        assert receipt["filename"].endswith(".webm") and "damaged" in receipt["reason"]
    await run_core(tmp_path, steps)


@pytest.mark.asyncio
async def test_a_voice_note_is_heard_as_the_message_and_its_receipt_follows(tmp_path, monkeypatch):
    listening = Listening()

    async def available(_client=None):
        return True

    monkeypatch.setattr(audio, "enabled_async", available)
    monkeypatch.setattr(audio, "evidence", listening)

    async def steps(core, provider, reader, writer, cid):
        voice = await upload(reader, writer, cid, "Voice note.webm", VOICE, mime="audio/webm")
        song = await upload(reader, writer, cid, "song.webm", VOICE, mime="audio/webm")
        sent = await request(reader, writer, "submission.send", {
            "client_submission_id": "voice-heard", "conversation_id": cid, "text": "",
            "attachments": [{"ref": voice, "add_to_knowledge": False, "voice_note": True},
                            {"ref": song, "add_to_knowledge": False}]})
        assert sent["ok"], sent
        await settled(core)
        rid = sent["result"]["request_id"]
        row = state(core, rid)
        assert row["state"] == "completed" and provider.calls == 1
        # The recording's intent travels with the request; the ordinary file stays evidence.
        assert [call["voice"] for call in listening.calls] == [True, False]
        assert '"voice_note":true' in row["attachments"].replace(" ", "")
        (event,) = receipts(core, rid)
        assert [r["index"] for r in event["receipts"]] == [0, 1]
        assert [r["filename"] for r in event["receipts"]] == ["Voice_note.webm", "song.webm"]
        assert event["message_id"] and event["conversation_id"] == cid
    await run_core(tmp_path, steps)


@pytest.mark.asyncio
async def test_a_voice_note_with_typed_text_still_runs_when_it_cannot_be_heard(tmp_path,
                                                                               monkeypatch):
    async def available(_client=None):
        return True

    async def damaged(*_args, **_kwargs):
        raise ValueError("Audio is unsupported, damaged, encrypted, or exceeded worker limits.")

    monkeypatch.setattr(audio, "enabled_async", available)
    monkeypatch.setattr(audio, "evidence", damaged)

    async def steps(core, provider, reader, writer, cid):
        ref = await upload(reader, writer, cid, "Voice note.webm", VOICE, mime="audio/webm")
        sent = await request(reader, writer, "submission.send", {
            "client_submission_id": "voice-text", "conversation_id": cid, "text": "Summarize",
            "attachments": [{"ref": ref, "add_to_knowledge": False, "voice_note": True}]})
        assert sent["ok"], sent
        await settled(core)
        rid = sent["result"]["request_id"]
        assert state(core, rid)["state"] == "completed" and provider.calls == 1
        (event,) = receipts(core, rid)
        assert event["receipts"][0]["status"] == "unavailable"
    await run_core(tmp_path, steps)


@pytest.mark.asyncio
async def test_a_voice_note_must_be_audio_and_its_flag_a_boolean(tmp_path):
    async def steps(core, provider, reader, writer, cid):
        text = await upload(reader, writer, cid, "notes.txt", b"not audio")
        voice = await upload(reader, writer, cid, "Voice note.webm", VOICE, mime="audio/webm")
        for attachment, message in (
                ({"ref": text, "add_to_knowledge": False, "voice_note": True},
                 "A voice note must be audio"),
                ({"ref": voice, "add_to_knowledge": False, "voice_note": "yes"},
                 "Invalid voice note flag")):
            refused = await request(reader, writer, "submission.send", {
                "client_submission_id": f"bad-{message[:6]}", "conversation_id": cid,
                "text": "", "attachments": [attachment]})
            assert refused["ok"] is False and refused["error"]["message"] == message
        assert provider.calls == 0
    await run_core(tmp_path, steps)
