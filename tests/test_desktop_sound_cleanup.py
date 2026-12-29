"""Profile housekeeping must not remove edits or take ownership of reserved paths."""

import asyncio
import hashlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.discord.housekeeping import Housekeeping
from src.discord.wiring import shutdown_services
from src.tools.sound import Clip, ClipLibrary, sweep_clips


@pytest.mark.parametrize("failure", [None, OSError("studio unavailable")])
async def test_shutdown_closes_studio_and_browser_even_on_failure(failure):
    studio = SimpleNamespace(close=AsyncMock(side_effect=failure))
    browser = SimpleNamespace(shutdown=AsyncMock())
    components = SimpleNamespace(sound_tools=SimpleNamespace(studio=studio))
    await shutdown_services(SimpleNamespace(components=components, browser_manager=browser))
    studio.close.assert_awaited_once_with()
    browser.shutdown.assert_awaited_once_with()


@pytest.mark.parametrize("fail_first", [False, True])
async def test_housekeeping_keeps_edits_and_files_at_unwritten_paths(
    tmp_path, monkeypatch, fail_first,
):
    index = tmp_path / "profile" / "sound"
    work = tmp_path / "workspace" / "sound"
    work.mkdir(parents=True)
    library = ClipLibrary(index)
    now = time.time()
    original = b"placeholder, not media"
    digest = hashlib.sha256(original).hexdigest()
    for label in ("old", "recent", "edited", "unwritten"):
        path = work / f"{label}.wav"
        days = 29 if label == "recent" else 31
        library.add(Clip(label, now - days * 86400, "one", ("task",), label, str(path),
                         digest="" if label == "unwritten" else digest))
        if label != "unwritten":
            path.write_bytes(original)
    keep = {"edited.wav": b"my later revision", "unwritten.wav": b"my unrelated document",
            "untracked.txt": b"ordinary document"}
    for name, data in keep.items():
        (work / name).write_bytes(data)
    audio = Mock(return_value=None)
    monkeypatch.setattr("src.audio.store.sweep_audio_store", audio)
    if fail_first:
        # A failed clip sweep must not stop either cleanup on the next tick.
        def sweep(path):
            if audio.call_count == 1:
                raise OSError("index unavailable")
            return sweep_clips(path)

        monkeypatch.setattr("src.tools.sound.sweep_clips", sweep)
    keeper = Housekeeping(get_config=SimpleNamespace, sessions=None, sound_dir=index,
                          channel_state=SimpleNamespace(last_cleanup=now, cleanup_interval=600),
                          prompt_builder=None, agent_manager=None, channel_logger=None,
                          fts_index=None)
    keeper.start(tick_seconds=0.01)
    try:
        async with asyncio.timeout(4):
            while audio.call_count < 2 + fail_first:
                await asyncio.sleep(0.005)
    finally:
        await keeper.stop()
    assert [clip.id for clip in library.clips()] == ["recent"]
    assert {p.name: p.read_bytes() for p in work.iterdir()} == {**keep, "recent.wav": original}
