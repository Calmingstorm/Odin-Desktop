"""Desktop's profile-local Sound owner, durable WAV delivery and shutdown (#936)."""

import asyncio
import base64
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

from src.tools.sound import ClipLibrary
from tests.fakes.sound import FakeSound
from tests.test_desktop_post_file_retained import d17_graph as graph_fixture
from tests.test_desktop_post_file_retained import run_tool

graph = graph_fixture  # Real request binding and artifact store, network disabled.


async def test_sound_uses_current_codex_pool_and_closes_once(graph, monkeypatch):
    engine, requests, _, _, _, _, cfg = graph
    gateway = engine.deps.llm_gateway
    studio = engine.deps.native_tools.owners["sound"].studio
    assert studio.available()
    with monkeypatch.context() as patch:
        patch.setattr(gateway, "codex_client", None)
        assert not studio.available()
    assert studio.available()
    cfg.openai_codex.enabled = False
    assert not studio.available()

    close = AsyncMock(wraps=studio.close)
    monkeypatch.setattr(studio, "close", close)
    await requests.close()
    await engine.close()
    await engine.close()
    close.assert_awaited_once_with()


async def test_both_tools_post_the_saved_wav_under_their_own_authority(graph, monkeypatch):
    engine, requests, _, transcript, artifacts, cid, cfg = graph
    studio = engine.deps.native_tools.owners["sound"].studio
    service = FakeSound()
    monkeypatch.setattr(studio._backend, "call", service.call)
    monkeypatch.setattr(studio._backend, "fetch", service.fetch)
    authorize = Mock(wraps=artifacts.authorize)
    monkeypatch.setattr(artifacts, "authorize", authorize)

    await run_tool(graph, "generate_audio", {"description": "Rain", "seconds": 1})
    library = ClipLibrary(engine.deps.paths.data_dir / "sound")
    [clip] = library.clips()
    path = Path(clip.path)
    assert path.parent == Path(cfg.tools.local_working_dir) / "sound"
    wav = path.read_bytes()
    assert wav.startswith(b"RIFF")
    await run_tool(graph, "audio_library", {"action": "get_clip", "clip": clip.id, "post": True})
    assert len(service.orders()) == 1
    producers = [call.args[0] for call in authorize.call_args_list]
    assert producers == ["generate_audio", "audio_library"]

    # The engine timer must expire this profile's copy, not the posted bytes.
    library.save(replace(clip, created=0))
    keeper = engine.deps.housekeeping
    keeper.start(tick_seconds=0.01)
    try:
        async with asyncio.timeout(3):
            while path.exists():
                await asyncio.sleep(0.01)
    finally:
        await keeper.stop()
    assert not library.clips()
    rows = [row for row in transcript.list(cid)["items"] if row.get("artifacts")]
    assert len(rows) == 2
    for row in rows:
        assert row["author"] == "odin" and row["role"] == "notice"
        [file] = row["artifacts"]
        assert file["mime"] == "audio/wav" and file["name"].endswith(".wav")
        page = artifacts.read(file["ref"], 0, len(wav), owner=requests.authority.owner_id,
                              conversation_id=cid)
        assert base64.b64decode(page["data_b64"]) == wav


async def test_sound_rejects_unbound_publication(graph, monkeypatch):
    engine, requests, *_ = graph
    sound = engine.deps.native_tools.owners["sound"]
    send = AsyncMock()
    monkeypatch.setattr(requests.delivery, "send", send)
    with pytest.raises(PermissionError, match="Untrusted request"):
        await sound._publish(object(), b"data", "sample.wav", "audio_library")
    send.assert_not_awaited()
