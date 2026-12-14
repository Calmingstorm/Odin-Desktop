"""The macOS boundary for Odin's audio worker, natively (src/desktop/platform/macos_audio.py).

The supervisor is built from its reviewed source (app/packaging/macos/media), and a small program
compiled here stands in for the FFmpeg build (copies of Apple's own programs cannot run outside
their place): it copies its input, reads a named file, writes without end, blocks, or allocates.
Each runs under the real supervisor and Seatbelt profile, so these prove what the boundary refuses
and how a run ends, with no media.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from threading import Event, Timer
from time import monotonic

import pytest

from src.audio import _worker
from src.desktop.platform import macos_audio

ROOT = Path(__file__).resolve().parents[2]
STAND_IN = r"""
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
int main(int argc, char **argv) {
  const char *mode = argc > 1 ? argv[1] : "cat";
  char buffer[65536]; ssize_t n;
  if (!strcmp(mode, "cat")) {
    while ((n = read(0, buffer, sizeof buffer)) > 0) write(1, buffer, (size_t)n);
    return 0;
  }
  if (!strcmp(mode, "read")) {
    int fd = open(argv[2], O_RDONLY);
    if (fd < 0) { perror("open"); return 1; }
    while ((n = read(fd, buffer, sizeof buffer)) > 0) write(1, buffer, (size_t)n);
    return 0;
  }
  if (!strcmp(mode, "write")) {
    memset(buffer, 'y', sizeof buffer);
    for (;;) if (write(1, buffer, sizeof buffer) < 0) return 3;
  }
  if (!strcmp(mode, "sleep")) { for (;;) pause(); }
  if (!strcmp(mode, "exit")) return 0;
  if (!strcmp(mode, "alloc")) {
    long mib = atol(argv[2]); static char *keep[4096];
    for (long i = 0; i < mib; i += 16) {
      char *p = malloc(16L << 20); if (!p) return 3;
      for (long j = 0; j < (16L << 20); j += 4096) p[j] = 1;
      keep[i / 16] = p; __asm__ volatile("" :: "r"(p) : "memory");
    }
    printf("allocated %ld\n", mib); return 0;
  }
  return 2;
}
"""

@pytest.fixture(scope="module")
def runtime(tmp_path_factory):
    root = tmp_path_factory.mktemp("runtime")
    subprocess.run([str(ROOT / "app/packaging/macos/media/build.sh"),
                    str(root / "odin-media-supervisor")], check=True)
    folder = root / "ffmpeg"
    folder.mkdir()
    source = root / "stand-in.c"
    source.write_text(STAND_IN)
    subprocess.run(["xcrun", "clang", "-O1", "-o", str(folder / "ffmpeg"), str(source)],
                   check=True)
    shutil.copyfile(folder / "ffmpeg", folder / "ffprobe")
    (folder / "ffprobe").chmod(0o755)
    return root


@pytest.fixture
def packaged(runtime, monkeypatch):
    monkeypatch.setattr(macos_audio, "_runtime", lambda: runtime)
    return runtime


def files(data: bytes = b""):
    source = macos_audio.private_temporary_file()
    source.write(data)
    return source, macos_audio.private_temporary_file(), macos_audio.private_temporary_file()


def run(program, args, *, data=b"", limit=4096, **options):
    source, output, diagnostics = files(data)
    try:
        macos_audio.run(program, args, source=source, output=output, diagnostics=diagnostics,
                        output_limit=limit, stop=options.pop("stop", Event()), **options)
        return output.read(), b""
    except BaseException as error:
        diagnostics.seek(0)
        error.diagnostics = diagnostics.read()
        raise
    finally:
        for file in (source, output, diagnostics):
            file.close()


def test_the_input_is_a_read_only_open_of_its_own():
    source = macos_audio.private_temporary_file()
    source.write(b"abc")
    source.flush()
    reader = source.odin_reader
    assert os.pread(reader, 3, 0) == b"abc"
    with pytest.raises(OSError):
        os.write(reader, b"x")
    assert os.fstat(reader).st_nlink == 0  # anonymous once made
    source.close()
    with pytest.raises(OSError):
        os.fstat(reader)  # closed with its file


def test_a_worker_reads_its_input_and_writes_its_output(packaged):
    assert run("ffmpeg", ["cat"], data=b"hello sandbox")[0] == b"hello sandbox"


def test_it_cannot_read_a_file_outside_the_worker(packaged, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("private")
    stand_in = str(packaged / "ffmpeg" / "ffmpeg")
    assert subprocess.run([stand_in, "read", str(secret)], capture_output=True).stdout == b"private"
    with pytest.raises(ValueError, match="unsupported, damaged") as error:
        run("ffmpeg", ["read", str(secret)])
    assert b"Operation not permitted" in error.value.diagnostics


def test_writing_past_the_file_size_limit_stops_the_worker(packaged):
    with pytest.raises(ValueError, match="unsupported, damaged") as error:
        run("ffprobe", ["write"])
    assert b"odin-media-supervisor: stopped: signal 25" in error.value.diagnostics  # SIGXFSZ


def test_memory_past_the_footprint_limit_stops_the_worker(packaged):
    assert run("ffmpeg", ["alloc", "64"])[0] == b"allocated 64\n"
    with pytest.raises(ValueError, match="unsupported, damaged") as error:
        run("ffmpeg", ["alloc", "4096"])
    assert b"stopped: memory limit" in error.value.diagnostics


def test_a_stop_and_the_deadline_end_the_worker(packaged, runtime):
    stop = Event()
    Timer(0.3, stop.set).start()
    started = monotonic()
    with pytest.raises(_worker._StoppedError):
        run("ffmpeg", ["sleep"], stop=stop)
    with pytest.raises(ValueError, match="time limit"):
        run("ffmpeg", ["sleep"], probe_deadline=monotonic() + 0.5)
    assert monotonic() - started < 10
    left = subprocess.run(["pgrep", "-f", f"{runtime}/ffmpeg/ffmpeg sleep"],
                          capture_output=True, text=True).stdout
    assert left == ""


def test_a_sandbox_that_cannot_start_is_a_start_error(packaged, monkeypatch):
    monkeypatch.setattr(macos_audio, "profile", lambda worker: "(version 1)(not a profile")
    with pytest.raises(_worker._StartError) as error:
        run("ffmpeg", ["cat"], probe_deadline=monotonic() + 5)
    assert error.value.reason == "Seatbelt sandbox setup failed"


def test_only_the_packaged_pieces_run(monkeypatch, runtime, tmp_path):
    monkeypatch.setattr(macos_audio, "_runtime", lambda: None)
    assert "needs the packaged app" in macos_audio.requirements()
    with pytest.raises(_worker._StartError):
        run("ffmpeg", ["cat"], probe_deadline=monotonic() + 5)
    empty = tmp_path / "runtime"
    (empty / "ffmpeg").mkdir(parents=True)
    monkeypatch.setattr(macos_audio, "_runtime", lambda: empty)
    assert "odin-media-supervisor is missing" in macos_audio.requirements()
    shutil.copyfile(runtime / "odin-media-supervisor", empty / "odin-media-supervisor")
    (empty / "odin-media-supervisor").chmod(0o755)
    assert "ffprobe is missing" in macos_audio.requirements()
    for name in ("ffprobe", "ffmpeg"):
        shutil.copyfile(runtime / "ffmpeg" / "ffmpeg", empty / "ffmpeg" / name)
        (empty / "ffmpeg" / name).chmod(0o755)
    assert macos_audio.requirements() is None
    (empty / "ffmpeg" / "ffmpeg").chmod(0o777)  # writable by others: not ours to run
    assert "ffmpeg is missing or not executable" in macos_audio.requirements()


def test_an_input_without_its_own_reader_is_refused(packaged):
    with tempfile.TemporaryFile() as plain, tempfile.TemporaryFile() as out, \
            tempfile.TemporaryFile() as diagnostics:
        with pytest.raises(_worker._StartError) as error:
            macos_audio.run("ffmpeg", [], source=plain, output=out, diagnostics=diagnostics,
                            output_limit=4096, stop=Event(), probe_deadline=monotonic() + 5)
    assert error.value.reason == "no independent read-only audio input"


def test_the_profile_quotes_the_worker_path():
    text = macos_audio.profile('/tmp/odd "name"\\x')
    assert '(deny default)' in text and '(import "dyld-support.sb")' in text
    assert '\\"name\\"\\\\x' in text


def test_a_supervisor_that_cannot_start_or_refuses_its_setup_is_a_start_error(packaged,
                                                                              monkeypatch):
    with monkeypatch.context() as patch:
        def missing(*_args, **_kwargs):
            raise OSError("no supervisor")

        patch.setattr(macos_audio.subprocess, "Popen", missing)
        with pytest.raises(_worker._StartError) as error:
            run("ffmpeg", ["cat"], probe_deadline=monotonic() + 5)
        assert error.value.reason == "media supervisor startup unavailable"
    # A limit the supervisor refuses to apply is its setup failing, never the media's fault.
    monkeypatch.setattr(macos_audio, "_FOOTPRINT_MIB", 1)
    with pytest.raises(_worker._StartError) as error:
        run("ffmpeg", ["cat"], probe_deadline=monotonic() + 5)
    assert error.value.reason == "the media supervisor could not set up the worker"


def test_output_over_the_callers_limit_is_refused_after_the_run(packaged):
    # Under the file-size cap (at least 256 KiB) but over this call's own limit.
    with pytest.raises(ValueError, match="output limit"):
        run("ffmpeg", ["cat"], data=b"x" * 5000, limit=100)


def test_a_worker_that_exits_at_once_is_collected_without_waiting_for_events(packaged):
    # The supervisor watches the process before anything else: one that has already exited
    # (ESRCH) is collected at once, never waited for on a queue nothing else was added to.
    for _ in range(20):
        started = monotonic()
        assert run("ffmpeg", ["exit"], probe_deadline=monotonic() + 10) == (b"", b"")
        assert monotonic() - started < 5

