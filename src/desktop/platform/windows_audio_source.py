"""Windows variants for ``analyze_audio``'s managed-host sources.

Odin reads a host file through ``src/tools/handlers/binary_regular.py`` (Linux O_PATH and
procfs, or the macOS reader, locally; bare ``ssh`` with a POSIX session remotely) and checks
its path as a POSIX path. On Windows the path rules follow the target and the transport the
client: the local host reads a drive or UNC path through Desktop's link-refusing opener, and a
Linux or macOS host is read over the bundled OpenSSH with Odin's own reader script, under
Odin's byte limit and change checks. Remote Windows PCs use Odin's regular Windows reader.
"""
from __future__ import annotations

import asyncio
import errno
import inspect
import os
import re
import shlex
from pathlib import PureWindowsPath

from ...tools.handlers.binary_regular import (
    HOST_AUDIO_MAX_BYTES,
    _check_regular,
    _read_checked,
    _read_regular,
    _read_regular_macos,
)
from ...tools.ssh_options import KEEPALIVE_OPTIONS
from .windows_read import _DEVICE_PATH, is_absolute
from .windows_ssh import (
    COMMAND_LINE_LIMIT,
    CREATE_NO_WINDOW,
    command_line_units,
    end_client,
    known_hosts_option,
    openssh,
)

_LOCAL_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")


def host_path_ok(path: str) -> bool:
    """A POSIX path for a Linux or macOS host, or a drive or UNC path for this computer."""
    return is_absolute(path) and bool(PureWindowsPath(path).name)


def host_filename(path: str) -> str:
    return PureWindowsPath(path).name


def _read_local(path: str, max_bytes: int) -> bytes:
    from .windows_files import open_plain, to_fd

    # Device and pipe names are refused before anything is opened (opening a pipe connects).
    if not _LOCAL_PATH.match(path) or _DEVICE_PATH.match(path):
        raise OSError(errno.EINVAL, "not a regular file", path)
    fd = to_fd(open_plain(path), os.O_RDONLY)  # no link followed; folders and links refused
    try:
        info = os.fstat(fd)
        _check_regular(info, max_bytes)
        return _read_checked(fd, info, max_bytes)
    finally:
        os.close(fd)


async def read_regular_binary(target, path: str, *, max_bytes: int = HOST_AUDIO_MAX_BYTES) -> bytes:
    if target.local:
        try:
            return await asyncio.to_thread(_read_local, path, max_bytes)
        except OSError:
            raise ValueError("Could not read regular audio file on managed host.") from None
    if target.os == "windows":
        from ...tools.handlers.binary_regular import read_regular_binary as routed

        return await inspect.unwrap(routed)(target, path, max_bytes=max_bytes)
    reader = {"linux": _read_regular, "macos": _read_regular_macos}.get(target.os)
    if reader is None:
        raise ValueError("Managed audio file reads require a Linux, macOS or Windows host.")
    if not path.startswith("/"):
        raise ValueError("Use an absolute regular-file path on the managed host.")
    # Odin's constant reader program and fixed argv, as the Linux original builds them.
    script = ("import os, stat, sys\n"
              + inspect.getsource(_check_regular) + "\n" + inspect.getsource(_read_checked)
              + "\n" + inspect.getsource(reader)
              + f"\ntry:\n    data = {reader.__name__}(sys.argv[1], int(sys.argv[2]))\n"
              + "except (OSError, ValueError):\n    sys.exit(2)\n"
              + "sys.stdout.buffer.write(data)\n")
    command = shlex.join(["python3", "-I", "-S", "-c", script, path, str(max_bytes)])
    ssh_args = [
        openssh("ssh"), "-T", "-i", target.key_path,
        "-o", known_hosts_option(target.known_hosts_path),
        "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes",
        "-o", "ConnectTimeout=10", *KEEPALIVE_OPTIONS, "-o", "BatchMode=yes",
        "-p", str(target.port),
        *(["-o", f"HostKeyAlias={target.host_key_alias}"] if target.host_key_alias else []),
        "--", f"{target.ssh_user}@{target.address}", command,
    ]
    if command_line_units(ssh_args) > COMMAND_LINE_LIMIT:
        raise ValueError("Could not read regular audio file on managed host.")
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *ssh_args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
        )
        assert proc.stdout is not None
        data_buffer = bytearray()
        while chunk := await proc.stdout.read(65536):
            if len(data_buffer) + len(chunk) > max_bytes:
                raise ValueError("Managed audio file exceeds its byte limit.")
            data_buffer.extend(chunk)
        if await proc.wait() or not data_buffer:
            raise ValueError("Could not read the regular audio file within the host byte limit.")
        return bytes(data_buffer)
    except OSError:
        raise ValueError("Could not read regular audio file on managed host.") from None
    finally:
        if proc is not None and proc.returncode is None:
            await end_client(proc)
