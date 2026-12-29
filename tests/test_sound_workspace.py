"""The clip list owns a saved copy, not whatever later occupies its name."""

import errno
import hashlib
import os
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.tools.sound import Clip, ClipLibrary, Order, SoundStudio, service
from tests.fakes.sound import FakeSound


@pytest.mark.parametrize("change", ["replace", "edit", "symlink"])
def test_cleanup_rechecks_the_file_after_hashing(tmp_path, monkeypatch, change):
    library = ClipLibrary(tmp_path / "index")
    path = tmp_path / "old.wav"
    path.write_bytes(b"original")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    library.add(Clip("old", 0, None, ("task",), "old", str(path), digest=digest))
    other = tmp_path / "other.wav"
    other.write_bytes(b"original" if change == "symlink" else b"new data")
    if change == "symlink":
        path.unlink()
        try:
            path.symlink_to(other)
        except PermissionError:
            pytest.skip("Creating symlinks is not permitted here")
    else:
        lstat = Path.lstat
        checks = 0

        def revise(current):
            nonlocal checks
            if current == path:
                checks += 1
                if checks == 2:
                    if change == "replace":
                        other.replace(path)
                    else:
                        path.write_bytes(b"new version")
            return lstat(current)

        monkeypatch.setattr(Path, "lstat", revise)
    library.forget_old(time.time())
    assert library.get("old") is None
    if change == "symlink":
        assert path.is_symlink() and other.read_bytes() == b"original"
    else:
        assert path.read_bytes() == (b"new data" if change == "replace" else b"new version")


@pytest.fixture
async def studio(tmp_path):
    config = SimpleNamespace(openai_codex=SimpleNamespace(enabled=True))
    instance = SoundStudio(backend=FakeSound(), library=ClipLibrary(tmp_path / "index"),
                           get_workspace=lambda: str(tmp_path), get_config=lambda: config)
    try:
        yield instance
    finally:
        await instance.close()


@pytest.mark.parametrize("refusal", [None, errno.EPERM, errno.ENOTSUP])
async def test_get_clip_keeps_the_edit_and_remembers_the_new_copy(
    studio, tmp_path, monkeypatch, refusal,
):
    attempts = []
    if refusal is not None:
        if os.name == "nt":
            pytest.skip("Windows publishes by rename")

        def refuse_link(source, target):
            attempts.append((target, source.read_bytes()))
            raise OSError(refusal, os.strerror(refusal))

        monkeypatch.setattr(os, "link", refuse_link)

    clip = await studio.make(Order.read({"description": "Rain", "seconds": 1}))
    path = Path(clip.path)
    original = path.read_bytes()
    assert original.startswith(b"RIFF") and hashlib.sha256(original).hexdigest() == clip.digest
    assert list(path.parent.iterdir()) == [path]
    path.write_bytes(b"user revision")
    restored = await studio.clip(clip.id)
    saved = Path(restored.path)
    assert saved.parent == path.parent and saved != path and saved.suffix == ".wav"
    assert saved.read_bytes() == original and path.read_bytes() == b"user revision"
    assert set(path.parent.iterdir()) == {path, saved}
    if refusal is not None:
        assert attempts == [(path, original), (path, original), (saved, original)]
    assert restored == replace(clip, path=str(saved))
    assert ClipLibrary(tmp_path / "index").get(clip.id) == restored
    assert await studio.clip(clip.id) == restored


@pytest.mark.parametrize("sample", [False, True])
async def test_first_save_does_not_take_an_occupied_name(studio, tmp_path, monkeypatch, sample):
    monkeypatch.setattr(service, "new_id", lambda: "snd_aaaaaa")
    path = tmp_path / "sound" / ("voice-sample-snd_aaaaaa.wav" if sample else "rain-snd_aaaaaa.wav")
    path.parent.mkdir()
    path.write_bytes(b"someone else's file")
    clip = (await studio.try_voice("voice_vc_old") if sample else
            await studio.make(Order.read({"description": "Rain", "seconds": 1})))
    saved = Path(clip.path)
    assert saved.parent == path.parent and saved != path and saved.read_bytes().startswith(b"RIFF")
    library = ClipLibrary(tmp_path / "index")
    assert library.forget_old(time.time() + 31 * 86400) == 1
    assert not saved.exists() and path.read_bytes() == b"someone else's file"
