"""The audio in OpenAI Sound's files: joining, loudness, and plain 16-bit WAV files."""

from __future__ import annotations

import hashlib
import os
import secrets
import stat
import struct
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ...desktop.ipc_auth import private_parent

_CEILING = 10 ** (-1.5 / 20)  # loudest moment of a raised clip: 1.5 dB below full
_MAX_GAIN = 10 ** (30 / 20)  # never lift near silence to a roar of noise
_BLOCK = 1 << 20
_MAX_COPY = 64 * 1024 * 1024  # Above a three-minute stereo WAV at 48 kHz.


class WavError(ValueError):
    """Not a WAV this module can read."""


@dataclass(frozen=True, slots=True)
class Wav:
    rate: int
    channels: int
    pcm: bytes = field(repr=False)  # signed 16-bit little-endian

    @property
    def seconds(self) -> float:
        return len(self.pcm) / (self.rate * self.channels * 2)


def _chunks(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise WavError("not a WAV file")
    at = 12
    while at + 8 <= len(data):
        size = int.from_bytes(data[at + 4:at + 8], "little")
        yield data[at:at + 4], data[at + 8:at + 8 + size]
        at += 8 + size + size % 2


def _to_int16(samples, gain: float) -> bytes:
    import numpy as np

    out = bytearray()
    for start in range(0, len(samples), _BLOCK):
        block = samples[start:start + _BLOCK].astype(np.float32) * gain
        out += np.rint(block).clip(-32768, 32767).astype("<i2").tobytes()
    return bytes(out)


def read_wav(data: bytes) -> Wav:
    """16-bit audio as it is. 32-bit float audio is raised first, then rounded:
    voice samples come as quiet floats and would lose detail the other way round."""
    import numpy as np

    parts: dict[bytes, bytes] = {}
    for name, body in _chunks(data):
        parts.setdefault(name, body)
    form, body = parts.get(b"fmt ", b""), parts.get(b"data", b"")
    if len(form) < 16 or not body:
        raise WavError("incomplete WAV file")
    tag, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", form)
    if tag == 0xFFFE and len(form) >= 26:
        tag = int.from_bytes(form[24:26], "little")
    if (tag, bits) not in ((1, 16), (3, 32)) or channels not in (1, 2) or not rate:
        raise WavError("unsupported WAV format")
    frame = channels * bits // 8
    body = body[:len(body) // frame * frame]
    if tag == 3:
        samples = np.nan_to_num(np.frombuffer(body, "<f4"), posinf=0.0, neginf=0.0)
        peak = float(np.abs(samples).max(initial=0.0))
        body = _to_int16(samples, min(_CEILING / peak if peak else 1.0, _MAX_GAIN) * 32768)
    return Wav(rate, channels, body)


def join(part: Wav, base: Wav | None = None, gain: float = 1.0) -> tuple[Wav, float]:
    """(the earlier audio followed by the new part, the volume applied to all of it).

    The service's speech and quiet ambience arrive some 20 dB below normal, so a
    clip is raised until its loudest moment is just below full. ``base`` already
    has ``gain`` applied: the new part gets the same volume, so the voice does not
    jump, and both are lowered together when the new part would distort.
    """
    import numpy as np

    new = np.frombuffer(part.pcm, "<i2")
    peak = max(int(new.max(initial=0)), -int(new.min(initial=0)))
    best = min(max(1.0, _CEILING * 32768 / peak), _MAX_GAIN) if peak else _MAX_GAIN
    if base is None:
        return Wav(part.rate, part.channels, _to_int16(new, best)), best
    if (base.rate, base.channels) != (part.rate, part.channels):
        raise WavError("the new part has another WAV format than the clip")
    level = min(gain, best)
    before = base.pcm
    if level < gain:
        before = _to_int16(np.frombuffer(before, "<i2"), level / gain)
    return Wav(part.rate, part.channels, before + _to_int16(new, level)), level


@contextmanager
def sound_directory(directory: Path, *, create: bool = False):
    """Hold the private folder under a resolved workspace or profile, never a link.

    Only the sound folder may be created here. In particular, fetching or
    expiring an old clip must not recreate a previous workspace.
    """
    if not directory.is_absolute() or ".." in directory.parts or not directory.name:
        raise PermissionError("Expected an absolute sound directory")
    if sys.platform == "win32":
        from ...desktop.platform import win32, windows_files

        with windows_files.held(directory.parent) as parent:
            if parent.path != directory.parent:
                raise PermissionError("The sound folder's parent has changed")
            if create:
                windows_files._create_directory(directory)
            # Do not repair a shared workspace folder, or a junction's target.
            if directory.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise PermissionError("Unexpected link to a sound folder")
            with windows_files.held(directory) as chain:
                if chain.path != directory:
                    raise PermissionError("Unexpected link to a sound folder")
                security = win32.object_security(chain.handle)
                if (security.owner not in windows_files.own_sids()
                        or not windows_files.dacl_is_private(security, children=True)):
                    raise PermissionError("The sound folder is not private")
                yield chain
        return

    resolved, parent_fd = private_parent(directory)
    try:
        if resolved != directory:
            raise PermissionError("The sound folder's parent has changed")
        if create:
            try:
                os.mkdir(directory.name, 0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
        fd = os.open(directory.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                     dir_fd=parent_fd)
    finally:
        os.close(parent_fd)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("The sound folder is not private")
        if sys.platform == "darwin":
            from ...desktop.platform.macos_files import _refuse_grants

            _refuse_grants(fd, directory, "sound folder")
        yield fd
    finally:
        os.close(fd)


def check_private_file(info: os.stat_result) -> None:
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise PermissionError("Expected a private sound file")


def write_wav(path: Path, wav: Wav) -> str:
    """Write the file in one step and return its SHA-256."""
    stride = wav.channels * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(wav.pcm), b"WAVE", b"fmt ", 16, 1, wav.channels,
        wav.rate, wav.rate * stride, stride, 16, b"data", len(wav.pcm))
    with sound_directory(path.parent, create=True) as directory:
        if sys.platform == "win32":
            from ...desktop.platform.windows_files import publish

            publish(directory, path.name, header + wav.pcm)
        else:
            _publish(directory, path.name, header, wav.pcm)
    digest = hashlib.sha256(header)
    digest.update(wav.pcm)
    return digest.hexdigest()


def _publish(directory: int, name: str, header: bytes, pcm: bytes) -> None:
    # Its own temporary file: the same clip may be fetched twice at once.
    part = f".{name}.{secrets.token_hex(4)}.part"
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with open(fd, "wb") as out:
            out.write(header)
            out.write(pcm)
        os.replace(part, name, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        os.unlink(part, dir_fd=directory)
        raise


def _read(directory, name: str) -> bytes:
    if sys.platform == "win32":
        from ...desktop.platform.windows_files import read_file

        return read_file(directory, name, limit=_MAX_COPY + 1)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        check_private_file(os.fstat(fd))
        return stream.read(_MAX_COPY + 1)


def read_copy(path: Path, digest: str) -> bytes:
    """Bytes safe to post. Never pass a second, unchecked path open to the publisher."""
    with sound_directory(path.parent) as directory:
        data = _read(directory, path.name)
    if len(data) > _MAX_COPY or hashlib.sha256(data).hexdigest() != digest:
        raise OSError("The saved sound file has changed")
    return data


def remove_copy(path: Path, digest: str) -> None:
    """Only expire the bytes we saved, not an edit or replacement at that name."""
    try:
        with sound_directory(path.parent) as directory:
            if hashlib.sha256(_read(directory, path.name)).hexdigest() != digest:
                return
            if sys.platform == "win32":
                from ...desktop.platform.windows_files import remove

                remove(directory, path.name)
            else:
                os.unlink(path.name, dir_fd=directory)
    except FileNotFoundError:
        pass


def read_unchanged(path: Path, digest: str) -> Wav | None:
    """Our own copy, or None when it is gone or somebody edited it."""
    try:
        data = read_copy(path, digest)
    except OSError:
        return None
    return read_wav(data)
