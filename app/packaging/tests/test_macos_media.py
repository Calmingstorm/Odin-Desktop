"""The Mac media lane (macos_media.py): what it builds, checks and records, with the builds stubbed."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

PYTHON = Path(__file__).resolve().parents[1] / "python"
sys.path.insert(0, str(PYTHON))

import macos_media  # noqa: E402


def _apple_silicon(monkeypatch):
    monkeypatch.setattr(macos_media.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(macos_media.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(macos_media, "_compiler", lambda: "Apple clang version 21.0.0")


def _builds(tmp_path, monkeypatch, *, manifest_change=None, tamper=None):
    """Stub the two builds: build.sh writes the supervisor, build-macos.sh writes out/macos-arm64."""
    recipe = tmp_path / "ffmpeg"
    recipe.mkdir()
    (recipe / "build.py").write_text("# recipe stand-in\n")
    (recipe / "source").mkdir()
    (recipe / "source" / "ffmpeg-7.1.6.tar.xz").write_bytes(b"cached")
    monkeypatch.setattr(macos_media, "FFMPEG", recipe)
    calls = []

    def run(argv, check, env=None):
        calls.append(argv)
        if argv[0].endswith("build.sh"):
            Path(argv[1]).write_bytes(b"supervisor")
            Path(argv[1]).chmod(0o755)
            return
        # The recipe runs from a private copy, never from the checkout's folder.
        ran = Path(argv[0]).parent
        assert ran != recipe and (ran / "build.py").read_text() == "# recipe stand-in\n"
        assert (ran / "source" / "ffmpeg-7.1.6.tar.xz").read_bytes() == b"cached"
        out = ran / "out" / "macos-arm64"
        out.mkdir(parents=True)
        files = {"ffmpeg": b"ffmpeg binary", "ffprobe": b"ffprobe binary",
                 "NOTICE": b"notice", "COPYING.LGPLv2.1": b"lgpl"}
        for name, data in files.items():
            (out / name).write_bytes(data)
        (out / "ffmpeg").chmod(0o755)
        (out / "ffprobe").chmod(0o755)
        digest = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
        manifest = {"target": "macos-arm64", "version": "7.1.6", "tarball_url": "https://ffmpeg.org/x",
                    "tarball_sha256": "a" * 64, "signer_fingerprint": "F" * 40, "configure": "./configure",
                    "toolchain": {"compiler": "clang"},
                    "sha256": {"ffmpeg": digest["ffmpeg"], "ffprobe": digest["ffprobe"]},
                    "licenses": {"NOTICE": digest["NOTICE"], "COPYING.LGPLv2.1": digest["COPYING.LGPLv2.1"]}}
        manifest.update(manifest_change or {})
        (out / "manifest.json").write_text(json.dumps(manifest))
        if tamper:
            (out / tamper).write_bytes(b"changed after the manifest")

    monkeypatch.setattr(macos_media.subprocess, "run", run)
    return calls


def test_it_builds_on_apple_silicon_only(tmp_path, monkeypatch):
    monkeypatch.setattr(macos_media.platform, "system", lambda: "Linux")
    with pytest.raises(ValueError, match="Apple silicon"):
        macos_media.stage_media(tmp_path, tmp_path)


def test_it_stages_the_supervisor_and_the_checked_ffmpeg_build_and_records_them(tmp_path, monkeypatch):
    _apple_silicon(monkeypatch)
    calls = _builds(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    # A stale build left in the checkout is never shipped, and staging writes nothing there.
    stale = macos_media.FFMPEG / "out" / "macos-arm64"
    stale.mkdir(parents=True)
    (stale / "ffmpeg").write_bytes(b"old")
    record = macos_media.stage_media(runtime, tmp_path)
    assert [Path(call[0]).name for call in calls] == ["build.sh", "build-macos.sh"]
    assert (runtime / "ffmpeg" / "ffmpeg").read_bytes() == b"ffmpeg binary"
    assert [path.name for path in stale.iterdir()] == ["ffmpeg"]
    assert (stale / "ffmpeg").read_bytes() == b"old"
    assert not Path(calls[1][0]).exists()  # the private copy is gone with its build
    assert (runtime / "odin-media-supervisor").read_bytes() == b"supervisor"
    assert sorted(path.name for path in (runtime / "ffmpeg").iterdir()) == [
        "COPYING.LGPLv2.1", "NOTICE", "ffmpeg", "ffprobe", "manifest.json"]
    assert (runtime / "ffmpeg" / "ffmpeg").stat().st_mode & 0o777 == 0o755
    assert (runtime / "ffmpeg" / "NOTICE").stat().st_mode & 0o777 == 0o644
    assert record["name"] == "media"
    assert record["supervisor"]["executable_sha256"] == hashlib.sha256(b"supervisor").hexdigest()
    assert record["ffmpeg"]["version"] == "7.1.6"
    assert record["ffmpeg"]["executables"]["ffprobe"] == hashlib.sha256(b"ffprobe binary").hexdigest()
    assert "build.py" in record["ffmpeg"]["recipe_sha256"]
    with pytest.raises(ValueError, match="staged once"):
        macos_media.stage_media(runtime, tmp_path)


@pytest.mark.parametrize("change,tamper,message", [
    ({"target": "linux-x64"}, None, "not the pinned release"),
    ({"version": "7.0"}, None, "not the pinned release"),
    (None, "ffprobe", "ffprobe does not match"),
    (None, "NOTICE", "notice NOTICE"),
])
def test_a_build_that_does_not_match_its_manifest_is_refused(tmp_path, monkeypatch, change, tamper,
                                                              message):
    _apple_silicon(monkeypatch)
    _builds(tmp_path, monkeypatch, manifest_change=change, tamper=tamper)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    with pytest.raises(ValueError, match=message):
        macos_media.stage_media(runtime, tmp_path)
