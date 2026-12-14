"""The Mac app's media lane: the audio worker's supervisor and FFmpeg, beside the guardian.

Both are built here from reviewed source with the platform's own compiler, once per stage, and run
only from resources/runtime (src/desktop/platform/macos_audio.py):
  - odin-media-supervisor (app/packaging/macos/media), built like the guardian;
  - ffmpeg and ffprobe from the pinned, signature-verified FFmpeg release, built by the recipe in
    app/packaging/ffmpeg with its one minimal LGPL configuration.
The recipe's manifest is checked against what it built, and its notices ship beside the tools.
The source, build script and binary hashes and the compilers are recorded. Signing happens later,
with every other Mach-O under Resources (sign-macos-resources.py): none of these has a role.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
from pathlib import Path

PACKAGING = Path(__file__).resolve().parents[1]
MEDIA = PACKAGING / "macos" / "media"
FFMPEG = PACKAGING / "ffmpeg"
TARGET = "macos-arm64"
VERSION = "7.1.6"
EXECUTABLES = ("ffmpeg", "ffprobe")


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _compiler() -> str:
    return subprocess.run(["xcrun", "clang", "--version"], capture_output=True, text=True,
                          check=True).stdout.splitlines()[0]


def _build_ffmpeg(work: Path) -> tuple[Path, dict]:
    """Run the recipe in a private copy under ``work``: staging never writes into the
    checkout (a worktree stage's provenance covers every .json under app/packaging), and
    an earlier build can never be shipped."""
    recipe = work / "ffmpeg"
    recipe.mkdir()
    for path in FFMPEG.iterdir():
        if path.is_file() and not path.is_symlink():
            shutil.copy2(path, recipe / path.name)
    if (FFMPEG / "source").is_dir():
        # The recipe checks a cached tarball's digest before it uses it.
        shutil.copytree(FFMPEG / "source", recipe / "source", symlinks=False)
    out = recipe / "out" / TARGET
    env = {**os.environ, "JOBS": os.environ.get("JOBS", str(os.cpu_count() or 4))}
    subprocess.run([str(recipe / "build-macos.sh")], check=True, env=env)
    manifest = json.loads((out / "manifest.json").read_text())
    if manifest.get("target") != TARGET or manifest.get("version") != VERSION:
        raise ValueError("The FFmpeg build is not the pinned release for this target")
    for name in EXECUTABLES:
        built = out / name
        if (not built.is_file() or built.is_symlink() or not built.stat().st_mode & 0o111
                or manifest["sha256"].get(name) != _sha256(built)):
            raise ValueError(f"The FFmpeg build's {name} does not match its manifest")
    for name, digest in manifest["licenses"].items():
        if _sha256(out / name) != digest:
            raise ValueError(f"The FFmpeg build's notice {name} does not match its manifest")
    return out, manifest


def stage_media(bundle_root: Path, cache_dir: Path) -> dict:
    """Build ``bundle_root/odin-media-supervisor`` and ``bundle_root/ffmpeg``
    (resources/runtime)."""
    del cache_dir  # each stage builds from source; the recipe checks any cached tarball
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise ValueError("The media lane builds on Apple silicon only")
    root = Path(bundle_root)
    supervisor = root / "odin-media-supervisor"
    folder = root / "ffmpeg"
    for path in (supervisor, folder):
        if path.exists() or path.is_symlink():
            raise ValueError("The media lane is staged once; stage a new bundle root")
    subprocess.run([str(MEDIA / "build.sh"), str(supervisor)], check=True)
    if not supervisor.is_file() or supervisor.stat().st_mode & 0o111 == 0:
        raise ValueError("The media supervisor build left no executable")
    with tempfile.TemporaryDirectory(prefix="odin-media-recipe-") as temporary:
        out, manifest = _build_ffmpeg(Path(temporary))
        folder.mkdir()
        for name in EXECUTABLES:
            shutil.copyfile(out / name, folder / name)
            (folder / name).chmod(0o755)
        for name in [*manifest["licenses"], "manifest.json"]:
            shutil.copyfile(out / name, folder / name)
            (folder / name).chmod(0o644)
    return {
        "name": "media",
        "supervisor": {
            "source": "app/packaging/macos/media/odin-media-supervisor.c",
            "source_sha256": _sha256(MEDIA / "odin-media-supervisor.c"),
            "build_script_sha256": _sha256(MEDIA / "build.sh"),
            "executable": "odin-media-supervisor", "executable_sha256": _sha256(supervisor),
            "compiler": _compiler(), "license": "MIT",
        },
        "ffmpeg": {
            "version": manifest["version"], "target": manifest["target"],
            "tarball_url": manifest["tarball_url"], "tarball_sha256": manifest["tarball_sha256"],
            "signer_fingerprint": manifest["signer_fingerprint"],
            "configure": manifest["configure"], "toolchain": manifest["toolchain"],
            "recipe_sha256": {path.name: _sha256(path) for path in sorted(FFMPEG.iterdir())
                              if path.is_file() and not path.name.startswith(".")},
            "executables": {name: _sha256(folder / name) for name in EXECUTABLES},
            "license": "LGPL-2.1-or-later", "notices": sorted(manifest["licenses"]),
        },
    }
