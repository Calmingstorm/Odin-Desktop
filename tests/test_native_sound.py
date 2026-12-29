"""Sound at the Desktop publication boundary. Only the remote service is a fake."""

import base64
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.desktop.artifacts import ArtifactStore
from src.desktop.commands import JournalStore
from src.discord.native_tools import sound as layer
from src.tools.execution_outcome import OrderEvidence, ToolFailure, order_evidence
from src.tools.recovery import UNSAFE_TO_RETRY
from src.tools.risk_classifier import RiskLevel, classify_tool
from src.tools.sound import ClipLibrary, SoundError, SoundStudio, service
from tests.fakes import sound

NAMES = {"generate_audio", "audio_library"}


@pytest.fixture
async def tools(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_POLL_SECONDS", 0.0)
    workspace = tmp_path / "work"
    workspace.mkdir()
    config = SimpleNamespace(openai_codex=SimpleNamespace(enabled=True))
    backend = sound.FakeSound()
    studio = SoundStudio(backend=backend, library=ClipLibrary(tmp_path / "data" / "sound"),
                         get_config=lambda: config, get_workspace=lambda: str(workspace))
    registry = SimpleNamespace(snapshot=lambda: {"home": SimpleNamespace(local=True)})
    access = SimpleNamespace(is_host_allowed=lambda owner, alias: owner == "owner")
    executor = SimpleNamespace(host_registry=registry, _host_access=access)
    journal = JournalStore(tmp_path / "journal.sqlite3", "profile")
    store = ArtifactStore(journal, authorize=lambda tool, hosts, owner: tool in NAMES)
    posted = []

    async def publish(message, data, filename, tool):
        posted.append(store.publish(
            data, owner=message.owner_id, conversation_id="chat", request_id="request",
            name=filename, mime="audio/wav", tool=tool))

    native = layer.SoundTools(studio=studio, tool_executor=executor, publish=publish)

    async def make(owner="owner", **fields):
        return await native._handle_generate_audio(SimpleNamespace(owner_id=owner),
            {"description": "Soft rain", "seconds": 2, **fields})

    async def library(**fields):
        return await native._handle_audio_library(SimpleNamespace(owner_id="owner"), fields)

    try:
        yield SimpleNamespace(make=make, library=library, backend=backend, config=config,
                              studio=studio, posted=posted, store=store, workspace=workspace)
    finally:
        await studio.close()
        journal.close()


def assert_posted(tools, path):
    [item] = tools.posted
    assert item["mime"] == "audio/wav" and item["kind"] == "file"
    assert item["size"] == path.stat().st_size
    digest = hashlib.sha256()
    for offset in range(0, item["size"], tools.store.chunk_bytes):
        page = tools.store.read(item["ref"], offset, tools.store.chunk_bytes, owner="owner")
        data = base64.b64decode(page["data_b64"])
        if not offset:
            assert data.startswith(b"RIFF") and data[8:12] == b"WAVE"
        assert page["eof"] == (offset + len(data) == item["size"])
        digest.update(data)
    with path.open("rb") as file:
        assert digest.digest() == hashlib.file_digest(file, "sha256").digest()


@pytest.mark.parametrize("extend", [False, True])
async def test_full_length_wav_survives_artifact_delivery(tools, monkeypatch, extend):
    monkeypatch.setattr(sound, "RATE", 48000)
    if extend:
        base = await tools.make(seconds=90, post=False)
        assert "not posted" in base.output and not tools.posted
        clip = base.output.split()[1].rstrip(":")
        result = await tools.make(seconds=90, continue_clip=clip)
        assert f"{clip} and 90.0 new seconds" in result.output
    else:
        result = await tools.make(seconds=180)
    assert result.ok and "180.0 seconds" in result.output
    assert result.audit_metadata == {"backend": "openai", "speech": False, "seconds": 180,
                                    "parts": 2 if extend else 1, "delivery_status": "posted",
                                    "format": "wav"}
    path = Path(result.output.split(": home:")[1])
    assert path.parent == tools.workspace / "sound"
    assert path.stat().st_size == 34_560_044
    assert tools.posted[0]["name"] == "soft-rain.wav"
    assert_posted(tools, path)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and unprivileged symlinks")
async def test_existing_folder_linked_workspace_and_restored_clip(tools, tmp_path, monkeypatch):
    folder = tools.workspace / "sound"
    folder.mkdir()
    folder.chmod(0o755)
    linked = tmp_path / "linked-workspace"
    linked.symlink_to(tools.workspace, target_is_directory=True)
    monkeypatch.setattr(tools.studio, "_get_workspace", lambda: str(linked))
    made = await tools.make(post=False)
    clip = made.output.split()[1].rstrip(":")
    path = Path(made.output.split(": home:")[1])
    assert path.parent == linked / "sound" and path.is_file()
    path.chmod(0o644)
    (tmp_path / "restored.wav").hardlink_to(path)
    fetched = await tools.library(action="get_clip", clip=clip, post=True)
    assert fetched.ok and len(tools.backend.orders()) == 1
    assert_posted(tools, path)


async def test_saved_search_and_sample_explanation_without_delivery(tools):
    tools.backend.saved["two"] = {"voice_app": "An alto"}
    assert await tools.library(action="voices", search="saved") == (
        "Voices 1 to 1 of 1 for 'saved', best first:\nvoice_app (saved): An alto")
    tools.backend.asked.clear()
    result = await tools.library(action="try_voice", voice="voice_app", post=True)
    assert isinstance(result, ToolFailure) and not result.uncertain_outcome
    assert result == "A saved voice has no sample. Order a short line with it to hear it."
    assert not tools.posted and not tools.backend.asked


async def test_voices_are_found_tried_and_used(tools):
    listed = await tools.library(action="voices", search="calm older man", clip="", after="")
    assert listed == ("Voices 1 to 1 of 1 for 'calm older man', best first:\n"
                      "voice_vc_old: A calm man in his seventies, bass.")
    tried = await tools.library(action="try_voice", voice="voice_vc_old", post=True)
    assert "Sample of voice_vc_old, 1.5 seconds, posted as voice-sample.wav." in tried.output
    assert_posted(tools, Path(tried.output.split(": home:")[1]))
    spoken = await tools.make(script="Hello.", voice="voice_vc_old")
    assert spoken.audit_metadata["speech"]
    assert tools.backend.orders()[-1]["voice_id"] == "voice_vc_old"
    saved = await tools.library(action="save_voice", description="A robot", script="Beep.")
    assert saved == "Saved the voice voice_own_1. Use it as voice in generate_audio."
    assert "voice_own_1 (saved): A robot" in await tools.library(action="voices")
    assert "No voice matches 'xylophonist'" in await tools.library(
        action="voices", search="xylophonist")


async def test_long_lists_come_in_pages(tools, monkeypatch):
    monkeypatch.setattr(layer, "_VOICES_SHOWN", 1)
    monkeypatch.setattr(layer, "_CLIPS_SHOWN", 2)
    first = await tools.library(action="voices")
    assert first.startswith("Voices 1 to 1 of 2:") and first.endswith("More: after=1.")
    assert "voice_vc_young" in await tools.library(action="voices", after="1")
    assert "No more voice" in await tools.library(action="voices", after="9")
    assert await tools.library(action="clips") == "No clips were made yet."
    for words in ("Rain one", "Bell " + "x" * 200, "Rain two"):
        await tools.make(description=words, post=False)
    listed = (await tools.library(action="clips")).splitlines()
    assert listed[0] == "Clips 1 to 2 of 3, newest first:" and listed[-1] == "More: after=2."
    assert listed[1].endswith("2.0 s: Rain two") and len(listed[2]) < 230
    found = await tools.library(action="clips", search="RAIN")
    assert "of 2, newest first" in found and "Bell" not in found
    assert await tools.library(action="clips", search="drum") == "No earlier clip found."


@pytest.mark.parametrize(("fields", "words"), [
    ({"action": "try_voice"}, "needs the voice ID"), ({"action": "get_clip"}, "needs the clip ID"),
    ({"action": "save_voice", "description": "x"}, "needs a description of the voice and a script"),
    ({"action": "delete"}, "Unknown action"), ({}, "Unknown action"),
    ({"action": "get_clip", "clip": "snd_none"}, "no clip 'snd_none'"),
])
async def test_a_library_call_that_misses_something_says_what(tools, fields, words):
    result = await tools.library(**fields)
    assert isinstance(result, ToolFailure) and words in result and not tools.backend.asked


async def test_a_clip_that_cannot_be_posted_is_named_and_not_ordered_again(tools):
    tools.store.authorize = lambda *args: False
    result = await tools.make()
    assert not result.ok and result.error == "audio_delivery_failed"
    assert ". The clip exists, don't order it again.\nSaved until" in result.output
    assert result.audit_metadata["delivery_status"] == "upload_failed"
    clip = result.output.split()[1].rstrip(":")
    tools.store.authorize = lambda tool, *_: tool == "audio_library"
    again = await tools.library(action="get_clip", clip=clip, post=True)
    assert again.ok and len(tools.posted) == 1 and len(tools.backend.orders()) == 1


async def test_an_edited_copy_is_never_posted_as_the_clip(tools, monkeypatch):
    made = await tools.make(post=False)
    path = Path(made.output.split(": home:")[1])
    path.write_bytes(b"RIFF somebody else's audio")
    tools.backend.slow = 1
    clip = made.output.split()[1].rstrip(":")
    with monkeypatch.context() as patch:
        patch.setattr(service, "_WAIT_SECONDS", -1.0)
        later = await tools.library(action="get_clip", clip=clip, post=True)
    assert "still being made" in later.output and not tools.posted
    again = await tools.library(action="get_clip", clip=clip, post=True)
    assert again.ok and path.read_bytes() == b"RIFF somebody else's audio"
    restored = Path(again.output.split(": home:")[1])
    assert restored.parent == path.parent and restored != path
    assert_posted(tools, restored)
    assert len(tools.backend.orders()) == 1


async def test_a_clip_that_is_not_done_yet_is_told_and_fetched_later(tools, monkeypatch):
    monkeypatch.setattr(service, "_WAIT_SECONDS", -1.0)
    tools.backend.slow = 2
    result = await tools.make()
    assert result.ok and "still being made" in result.output
    assert "Don't order it again" in result.output
    clip = result.output.split()[1]
    assert "not fetched yet, use get_clip" in await tools.library(action="clips")
    tools.backend.slow = 0
    result = await tools.library(action="get_clip", clip=clip)
    assert f"Clip {clip}, 2.0 seconds, not posted." in result.output and not tools.posted


@pytest.mark.parametrize("function", ["generate_audio", "create_voice"])
async def test_an_order_without_an_answer_has_an_unknown_outcome(tools, function):
    tools.backend.fail[function] = [SoundError("The connection was lost.", sent=True),
                                    SoundError("OpenAI Sound refused: no.")]

    async def order():
        if function == "generate_audio":
            return await tools.make()
        return await tools.library(
            action="save_voice", description="A calm man.", script="Good evening.")

    run = OrderEvidence()
    token = order_evidence.set(run)
    try:
        lost = await order()
        assert isinstance(lost, ToolFailure) and lost.uncertain_outcome and "may have been" in lost
        assert run.orders == 1
        refused = await order()
        assert isinstance(refused, ToolFailure) and not refused.uncertain_outcome
        assert run.refused and run.orders == 1
        run.repeated = True
        assert "nothing was ordered" in await order()
        assert len(tools.backend.asked) == 2
    finally:
        order_evidence.reset(token)


async def test_problems_are_failures_in_plain_words(tools):
    tools.backend.fail["generate_audio"] = [SoundError("OpenAI Sound refused: no.")]
    for fields, words in (({}, "refused: no."), ({"seconds": 0}, "seconds from 0.1 to 180"),
                          ({"script": "Hi"}, "Speech needs a voice")):
        result = await tools.make(**fields)
        assert isinstance(result, ToolFailure) and words in result


async def test_live_account_and_local_host_access(tools):
    tools.config.openai_codex.enabled = False
    assert isinstance(await tools.make(), ToolFailure)
    tools.config.openai_codex.enabled = True
    tools.backend.logins = ()
    assert isinstance(await tools.library(action="voices"), ToolFailure)
    assert not tools.backend.asked
    tools.backend.logins = ("one",)
    assert "home:" not in (await tools.make(owner="other", post=False)).output
    assert ": home:" in (await tools.make(post=False)).output


def test_an_order_is_not_repeated_by_the_executor_and_costs_like_an_image():
    assert NAMES <= UNSAFE_TO_RETRY
    assert {classify_tool(name, {}).level for name in NAMES} == {RiskLevel.MEDIUM}
