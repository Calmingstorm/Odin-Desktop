"""Read a local Windows file on one checked handle, without a shell.

Both local and remote Windows reads give the same bounded byte window to Odin's
numbered and raw formatters. Only numbered reads decode PowerShell's UTF-16 files.
"""
from __future__ import annotations

import asyncio
import codecs
import errno
import os
import re
import stat
from io import TextIOWrapper

_WINDOWS_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def is_absolute(path: str) -> bool:
    """A POSIX path for a Linux host, or a drive or UNC path for the local Windows host."""
    return path.startswith("/") or bool(_WINDOWS_ABSOLUTE.match(path))


# The device namespaces (pipes, consoles, raw devices) and the pipe namespace by a server's
# name: not files (a drive path written with \\?\ is a file).
_DEVICE_PATH = re.compile(
    r"(?i)^[\\/][\\/](?:[.?][\\/](?![A-Za-z]:[\\/])|[^\\/]+[\\/]pipe(?:[\\/]|$))")


def _open_regular(path: str):
    """The file to read, opened once and checked on that very handle: reading a device or a
    pipe can block for good, and a worker thread can't be stopped. Device and pipe paths are
    refused before anything is opened (opening a pipe connects to it), and so is a directory
    or a link to one, as the command's own directory guard refuses it first: Windows can't
    open a folder, so ``open`` alone would call it a permission problem."""
    if _DEVICE_PATH.match(path):
        raise OSError(errno.EINVAL, "not a regular file", path)
    if os.path.isdir(path):
        raise IsADirectoryError(errno.EISDIR, "is a directory", path)
    stream = open(path, "rb")  # a device name (NUL, CON) opens as a device: nothing is read
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise OSError(errno.EINVAL, "not a regular file", path)
    return stream


def _window(stream, start: int, budget: int, raw_mode: bool) -> bytes:
    """As in windows_host.windows_read, a character takes at most four bytes.

    Count LFs even on very long lines without holding the skipped lines in memory.
    """
    newline = b"\n"
    if not raw_mode and os.fstat(stream.fileno()).st_size < 64 * 1024 * 1024:
        bom = stream.read(4)
        stream.seek(0)
        if bom.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-32" if bom == codecs.BOM_UTF32_LE else "utf-16"
            stream = TextIOWrapper(stream, encoding=encoding, errors="replace", newline="\n")
            newline = "\n"
    remaining = start - 1
    while remaining:
        chunk = stream.readline(64 * 1024)
        if not chunk:
            return b""
        if chunk.endswith(newline):
            remaining -= 1
    limit = max(0, 4 * budget + 8)
    data = stream.read(limit)
    return data.encode()[:limit] if isinstance(data, str) else data


def read_local(path: str, *, start: int, count: int, budget: int,
               raw_mode: bool) -> tuple[int, str]:
    """``(exit code, output)`` as the host transport returns them for the awk command."""
    from ...tools.windows_host.windows_read import numbered, raw

    try:
        with _open_regular(path) as stream:
            data = _window(stream, start, budget, raw_mode)
    except IsADirectoryError:
        return 1, f"Error: {path} is a directory, not a file.\n"
    except OSError as exc:
        return 2, f"read_file: cannot open {path}: {exc.strerror or exc}\n"
    make = raw if raw_mode else numbered
    return 0, make(data, start=start, count=count, budget=budget).decode("utf-8", "replace")


async def read_on_host(self, alias: str, *, path: str, start: int, count: int, budget: int,
                       raw_mode: bool):
    """The local Windows branch of read_file. Remote reads use the common handler."""
    from ...tools.command_shell import raw_command_result
    from ...tools.output_authorization import record_host
    from ...tools.ssh import is_local_address

    lease = self._acquire_host(alias)
    if not lease:
        return f"Unknown or disallowed host: {alias}"
    record_host(lease)
    with lease:
        if not is_local_address(lease.target.address):
            return f"Host changed before read_file: {alias}", 1
        code, output = await lease.run(lambda: asyncio.to_thread(
            read_local, path, start=start, count=count, budget=budget, raw_mode=raw_mode))
    return raw_command_result(code, output), code
