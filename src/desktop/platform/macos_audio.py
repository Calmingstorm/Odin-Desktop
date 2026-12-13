"""macOS boundary for Odin's audio worker: the bundled supervisor, Seatbelt and FFmpeg.

Odin runs FFmpeg and ffprobe under bubblewrap with prlimit (``src/audio/_worker.py``). macOS
has neither, so each run goes through ``odin-media-supervisor`` (app/packaging/macos/media),
which sets the CPU, file-size, core and descriptor limits on the worker alone, starts it under
a deny-by-default Seatbelt profile written here, enforces its own wall deadline and the
engine's link, and stops the worker when its memory footprint passes the limit. macOS refuses
an address-space limit this small (every process already reserves far more), so the footprint,
sampled every 2 ms and checked again at the worker's lifetime peak, is the memory measure.

Only the packaged app's own supervisor and FFmpeg build run; there is no fallback to anything
on the system, and any setup failure turns audio off until the probe passes again.
"""
from __future__ import annotations

import io
import os
import signal
import stat
import subprocess
import sys
import tempfile
from contextlib import suppress
from pathlib import Path
from threading import Event
from time import monotonic
from typing import BinaryIO

from ...audio._worker import (
    _ADDRESS_BYTES,
    _CPU_SECONDS,
    _DIAGNOSTIC_BYTES,
    _STOP_GRACE,
    _WALL_SECONDS,
    _start_error,
    _StoppedError,
)

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_FOOTPRINT_MIB = _ADDRESS_BYTES >> 20
_NOFILE = 64


def _runtime() -> Path | None:
    """The packaged runtime folder (resources/runtime), or None when run from source."""
    prefix = Path(sys.prefix).absolute()
    if prefix.name == "python" and prefix.parent.name == "runtime":
        return prefix.parent
    return None


def _executable(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_mode & 0o111 != 0
            and not info.st_mode & 0o022)


def _pieces() -> tuple[Path, Path] | str:
    runtime = _runtime()
    if runtime is None:
        return "audio input on macOS needs the packaged app's supervisor and FFmpeg"
    supervisor = runtime / "odin-media-supervisor"
    if not _executable(supervisor):
        return f"odin-media-supervisor is missing or not executable at {supervisor}"
    return supervisor, runtime / "ffmpeg"


def requirements() -> str | None:
    """The bundled supervisor and FFmpeg build, and Seatbelt, before any launch."""
    pieces = _pieces()
    if isinstance(pieces, str):
        return pieces
    _supervisor, folder = pieces
    for binary in ("ffprobe", "ffmpeg"):
        if not _executable(folder / binary):
            return f"{binary} is missing or not executable at {folder / binary}"
    if not os.path.isfile(SANDBOX_EXEC) or not os.access(SANDBOX_EXEC, os.X_OK):
        return f"Seatbelt (sandbox-exec) is missing or not executable at {SANDBOX_EXEC}"
    return None


def profile(worker: str) -> str:
    """Deny by default: dyld's own bootstrap rules, then execute and read the worker alone."""
    literal = os.path.realpath(worker).replace("\\", "\\\\").replace('"', '\\"')
    return ("(version 1)\n"
            "(deny default)\n"
            '(import "dyld-support.sb")\n'
            f'(allow process-exec (literal "{literal}"))\n'
            f'(allow file-read* (literal "{literal}"))\n')


class _PrivateFile(io.BufferedRandom):
    """An anonymous file with a second, read-only open made before its name was removed."""

    odin_reader: int

    def close(self) -> None:
        try:
            super().close()
        finally:
            reader, self.odin_reader = self.odin_reader, -1
            if reader >= 0:
                os.close(reader)


def private_temporary_file() -> _PrivateFile:
    """``TemporaryFile()`` for the worker: private, anonymous once made, plus a reader."""
    fd, path = tempfile.mkstemp(prefix="odin-audio-")
    reader = -1
    try:
        reader = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        made, opened = os.fstat(fd), os.fstat(reader)
        if ((made.st_dev, made.st_ino) != (opened.st_dev, opened.st_ino)
                or not stat.S_ISREG(made.st_mode) or made.st_nlink != 1):
            raise OSError("The private audio file changed before it was opened.")
    except BaseException:
        if reader >= 0:
            os.close(reader)
        os.close(fd)
        with suppress(OSError):
            os.unlink(path)
        raise
    try:
        os.unlink(path)
        file = _PrivateFile(io.FileIO(fd, "r+"))
    except BaseException:
        os.close(reader)
        os.close(fd)
        raise
    file.odin_reader = reader
    return file


def _stop(process: subprocess.Popen[bytes], link: int | None) -> None:
    # Closing the link asks the supervisor to kill and reap its worker, then exit.
    if link is not None:
        with suppress(OSError):
            os.close(link)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=_STOP_GRACE)
        return
    # The supervisor leads its own session and the worker is in its group. The supervisor
    # is not reaped yet, so its group cannot belong to anything else.
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def run(
    program: str,
    args: list[str],
    *,
    source: BinaryIO,
    output: BinaryIO,
    diagnostics: BinaryIO,
    output_limit: int,
    stop: Event,
    probe_deadline: float | None = None,
) -> None:
    if stop.is_set():
        raise _StoppedError
    checking = probe_deadline is not None
    deadline = monotonic() + _WALL_SECONDS if probe_deadline is None else probe_deadline
    if deadline <= monotonic():
        raise ValueError("Audio processing exceeded the worker time limit.")
    source.seek(0)
    output.seek(0)
    output.truncate()
    diagnostics.seek(0)
    diagnostics.truncate()
    pieces = _pieces()
    if isinstance(pieces, str):
        raise _start_error("The isolated audio worker is unavailable on this host.", pieces,
                           checking=checking)
    supervisor, folder = pieces
    reader = getattr(source, "odin_reader", -1)
    if reader < 0:
        raise _start_error("The isolated audio worker is unavailable on this host.",
                           "no independent read-only audio input", checking=checking)
    # The resolved path, in the profile and for the exec alike: Seatbelt matches resolved paths.
    worker = os.path.realpath(folder / program)
    # Its own deadline, a little after the engine's: it holds even if the engine stalls.
    wall_ms = max(1, int((deadline - monotonic() + _STOP_GRACE) * 1000))
    link_read, link = os.pipe()
    try:
        os.lseek(reader, 0, os.SEEK_SET)
        process = subprocess.Popen(
            [str(supervisor), "--link", str(link_read), "--wall-ms", str(wall_ms),
             "--footprint-mib", str(_FOOTPRINT_MIB), "--cpu", str(_CPU_SECONDS),
             "--fsize", str(max(output_limit, _DIAGNOSTIC_BYTES)), "--nofile", str(_NOFILE),
             "--profile", profile(worker), "--", worker, *args],
            stdin=reader, stdout=output, stderr=diagnostics, pass_fds=(link_read,), env={},
            cwd="/", close_fds=True, start_new_session=True,
        )
    except OSError:
        os.close(link)
        raise _start_error("The isolated audio worker is unavailable on this host.",
                           "media supervisor startup unavailable", checking=checking) from None
    finally:
        os.close(link_read)

    try:
        while True:
            if stop.is_set():
                raise _StoppedError
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ValueError("Audio processing exceeded the worker time limit.")
            try:
                status = process.wait(timeout=min(remaining, 0.1))
                break
            except subprocess.TimeoutExpired:
                continue
    finally:
        if process.poll() is None:
            _stop(process, link)
            link = None
        if link is not None:
            os.close(link)

    if os.fstat(diagnostics.fileno()).st_size > _DIAGNOSTIC_BYTES:
        raise ValueError("Audio processing exceeded the diagnostic limit.")
    diagnostics.seek(0)
    if status:
        message = diagnostics.read(_DIAGNOSTIC_BYTES)
        reason = ""
        if message.startswith(b"odin-media-supervisor: setup:"):
            reason = "the media supervisor could not set up the worker"
        elif message.startswith(b"sandbox-exec:"):
            reason = "Seatbelt sandbox setup failed"
        elif message.startswith(b"dyld"):
            reason = f"{program} could not load in the sandbox"
        elif message.startswith((b"Unrecognized option 'fd'", b"Unknown protocol 'fd'")):
            reason = f"{program} lacks the fd protocol required by FFmpeg 6.1 or newer"
        if reason:
            raise _start_error("The isolated audio worker could not start on this host.", reason,
                               checking=checking)
        raise ValueError("Audio is unsupported, damaged, encrypted, or exceeded worker limits.")
    if os.fstat(output.fileno()).st_size > output_limit:
        raise ValueError("Audio processing exceeded the worker output limit.")
    output.seek(0)
