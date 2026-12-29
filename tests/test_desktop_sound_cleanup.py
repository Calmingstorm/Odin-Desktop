"""Profile housekeeping must not remove edits or take ownership of reserved paths."""

import asyncio
import hashlib
import time
from types import SimpleNamespace
from unittest.mock import Mock

from src.discord.housekeeping import Housekeeping
from src.tools.sound import Clip, ClipLibrary


async def test_housekeeping_keeps_edits_and_files_at_unwritten_paths(tmp_path, monkeypatch):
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
    keeper = Housekeeping(get_config=SimpleNamespace, sessions=None, sound_dir=index,
                          channel_state=SimpleNamespace(last_cleanup=now, cleanup_interval=600),
                          prompt_builder=None, agent_manager=None, channel_logger=None,
                          fts_index=None)
    keeper.start(tick_seconds=0.01)
    try:
        async with asyncio.timeout(4):
            while audio.call_count < 2:
                await asyncio.sleep(0.005)
    finally:
        await keeper.stop()
    assert [clip.id for clip in library.clips()] == ["recent"]
    assert {p.name: p.read_bytes() for p in work.iterdir()} == {**keep, "recent.wav": original}
