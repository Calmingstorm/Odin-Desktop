"""Run Windows' SSH client paths against local relays, never an SSH server."""
from __future__ import annotations

import asyncio
import errno
import subprocess
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.desktop import platform
from src.tools import post_validation
from src.tools.command_shell import CommandUnavailable
from src.tools.process_manager import ProcessRegistry
from src.tools.windows_host import transport
from src.tools.windows_host.calls import NothingStarted, WindowsRead
from tests import windows_pc
from tests.test_remote_processes import _Lease
from tests.test_remote_processes import no_lifetime_tasks as no_lifetime_tasks
from tests.test_ssh_machine_replies import box  # noqa: F401 - login relay fixture
from tests.test_windows_payload_consumers import load_windows
from tests.test_windows_payload_consumers import resources as resources


@pytest.fixture
def client(monkeypatch, resources):
    """Keep the real package resolver, argv, pipes, protocol and process lifecycle."""
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    prefix = "src.desktop.platform."
    monkeypatch.setitem(sys.modules, prefix + "win32", SimpleNamespace())
    monkeypatch.setitem(sys.modules, prefix + "windows_files", SimpleNamespace(user_sid=None))
    monkeypatch.setitem(sys.modules, prefix + "windows_engine", SimpleNamespace(_publish_path=None))
    ssh = load_windows(monkeypatch, "windows_ssh")
    monkeypatch.setitem(sys.modules, prefix + "windows_ssh", ssh)
    monkeypatch.setattr(platform, "windows_ssh", ssh, raising=False)
    remote = load_windows(monkeypatch, "windows_remote")
    monkeypatch.setitem(sys.modules, prefix + "windows_remote", remote)
    monkeypatch.setattr(transport, "_WINDOWS_CLIENT", True)
    monkeypatch.setattr(transport, "_known", {})
    return SimpleNamespace(remote=remote, ssh=ssh, exe=resources / "tools/openssh/ssh.exe")


@pytest.fixture
def target(tmp_path):
    return replace(
        windows_pc.registry(tmp_path).get("pc"), port=2222, host_key_alias="pinned-pc",
        known_hosts_path=r"C:\My Profile\known_hosts", key_path=r"C:\My Profile\id",
    )


def relay(monkeypatch, client, target):
    """Check exactly what CreateProcess would see; let the stand-in run the last argument."""
    spawn = asyncio.create_subprocess_exec
    started = []

    async def start(*argv, **options):
        assert argv[:-1] == (
            str(client.exe), "-i", target.key_path,
            "-o", 'UserKnownHostsFile="C:/My Profile/known_hosts"',
            "-o", "StrictHostKeyChecking=yes", "-o", "IdentitiesOnly=yes",
            "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-o", "BatchMode=yes",
            "-p", "2222", "-o", "HostKeyAlias=pinned-pc", "ops@pc.test",
        )
        assert options.pop("creationflags") == 0x08000000
        proc = await spawn("ssh", *argv[1:], **options)
        started.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)
    return started


def posix(client, target, command, **options):
    return client.remote.run_ssh_command(
        target.address, command, target.key_path, target.known_hosts_path, ssh_user=target.ssh_user,
        port=target.port, host_key_alias=target.host_key_alias, timeout=5, machine_reply=True,
        **options,
    )


@pytest.mark.parametrize("foreground", [False, True])
@pytest.mark.usefixtures("box")
async def test_login_and_late_stderr_are_not_evidence(client, target, monkeypatch, foreground):
    started = relay(monkeypatch, client, target)
    callback = AsyncMock()
    assert await posix(client, target, "printf answer; printf warning >&2; exit 7",
                       end_with_channel=foreground, on_output=callback) == (7, "answerwarning")
    callback.assert_not_awaited()
    assert await posix(client, target, "true", end_with_channel=foreground) == (0, "")
    for proc in started:
        assert proc.stderr is not None
        assert proc.stdin.is_closing() if foreground else proc.stdin is None
    monkeypatch.setenv("NO_DISPATCH", "0")
    code, message = await posix(client, target, "true", end_with_channel=foreground)
    assert code == (0 if foreground else 1) and isinstance(message, CommandUnavailable)
    assert "Authorized use only." in message and "OPEN" in message


@pytest.mark.usefixtures("box")
async def test_channel_loss_is_not_retried_or_compared(client, target, monkeypatch):
    started = relay(monkeypatch, client, target)
    code, message = await posix(client, target, "echo ran; exit 255", end_with_channel=True,
                                max_retries=3)
    assert code == 255 and isinstance(message, CommandUnavailable) and len(started) == 1
    assert "ran" in message and "stty:" in message and "odin-reply-" not in message


async def test_overlong_line_does_not_pass_exit_nonzero(client, target, monkeypatch):
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    check = post_validation.Check(
        type="command", target="echo " + "𐐀" * 17000, compare="exit_nonzero",
    )
    code, message = await posix(client, target, check.target, end_with_channel=True)
    assert code == 1 and isinstance(message, CommandUnavailable)
    assert "Nothing was sent" in message and "𐐀" not in message
    assert post_validation._evaluate(check, code, message)[0] == "error"
    spawn.assert_not_awaited()


async def test_local_spawn_refusal_before_windows_ssh_starts(client, target, monkeypatch):
    spawn = AsyncMock(side_effect=OSError(errno.E2BIG, "argument list too long"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    code, message = await posix(client, target, "true")
    assert code == 1 and "Nothing was sent" in message
    spawn.assert_awaited_once()


@pytest.mark.usefixtures("box", "no_lifetime_tasks")
@pytest.mark.parametrize("case", ["start", "write", "oversized"])
async def test_windows_job_input(client, target, monkeypatch, tmp_path, case):
    target = replace(target, ssh_user="u" * 120, key_path="C:\\Long Profile\\" + "k" * 220,
                     known_hosts_path="C:\\Long Profile\\" + "h" * 220)
    spawn = asyncio.create_subprocess_exec
    lengths = []

    async def start(*argv, **options):
        lengths.append(client.ssh.command_line_units(argv))
        assert options.pop("creationflags") == 0x08000000
        return await spawn("ssh", *argv[1:], **options)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)

    async def execute(_target, command, timeout):
        return await posix(client, target, command, max_retries=1)

    reg = ProcessRegistry(remote_exec=execute, retention_dir=tmp_path / "jobs")
    lease = _Lease()
    if case == "start":
        result = await reg.start_remote(lease, "x" * 32768)
        assert "Nothing was sent" in result and "unknown" not in result
        assert not lengths and lease.release_count == 1 and not reg._processes
        return

    assert "Process started" in await reg.start_remote(lease, "exec cat")
    info = reg._processes[-1]
    try:
        if case == "oversized":
            result = await reg.write(-1, "x" * 32768)
            assert "Nothing was sent" in result and "unknown" not in result
            assert len(lengths) == 1 and not info.transport_unknown
            assert "status=running" in await reg.poll(-1)
            assert await reg.write(-1, "ok\n") == "Wrote 3 bytes to PID -1."
        else:
            text = "é'\n" * 2048
            assert await reg.write(-1, text) == "Wrote 8192 bytes to PID -1."
            assert len(lengths) == 2 and lengths[-1] <= client.ssh.COMMAND_LINE_LIMIT
            async with asyncio.timeout(5):
                while "output_bytes=8192" not in await reg.poll(-1):
                    await asyncio.sleep(0.02)
    finally:
        assert "killed" in await reg.kill(-1)


@pytest.mark.parametrize("python", [windows_pc.PYTHON, ""])
async def test_pc_uses_bundled_client_for_facts_commands_and_bytes(
    client, target, monkeypatch, tmp_path, python,
):
    pc = windows_pc.WindowsPc(monkeypatch, python=python)
    pc.banner = "Welcome without a line break"
    started = relay(monkeypatch, client, target)
    callback = AsyncMock()
    # A profile can have pooling enabled. Windows must never touch that pool.
    result = await transport.run_windows_command(
        target, "echo hello; exit 3", timeout=5, pool=object(), on_output=callback,
    )
    assert result == (3, "hello\n")
    callback.assert_awaited_once_with("hello\n")
    data = b"\xff\x00\r\n"
    (tmp_path / "sample").write_bytes(data)
    pc.files[r"C:\f"] = str(tmp_path / "sample")
    request = WindowsRead(r"$p='C:\f';$skip=1-1;$left=100", 100)
    assert await transport.run_windows_command(target, request, timeout=5) == (0, "")
    assert request.data == b"odin-file 0\n" + data
    assert pc.looked == 1 and len(started) == 3
    assert all(proc.stdin.is_closing() and proc.returncode is not None for proc in started)


@pytest.mark.parametrize("failure", ["missing", "too long"])
async def test_pc_cannot_start_without_its_client(client, target, monkeypatch, failure):
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    if failure == "missing":
        client.exe.unlink()
    else:
        target = replace(target, key_path="x" * 32767)
    code, message = await transport.run_windows_command(target, "true", timeout=5)
    assert code == 1 and isinstance(message, NothingStarted) and failure in message
    spawn.assert_not_awaited()


@pytest.mark.parametrize("phase", ["facts", "command", "read"])
async def test_pc_cancellation_reaps_by_handle_and_closes_stdin(client, target, monkeypatch, phase):
    if phase != "facts":
        facts = transport.PcFacts("python")
        monkeypatch.setattr(transport, "pc_facts", AsyncMock(return_value=facts))
    # A genuine asyncio child whose pipes remain open until the client is killed.
    spawn = asyncio.create_subprocess_exec
    ready = asyncio.Event()
    children = []

    async def hang(*argv, **options):
        options.pop("creationflags")
        proc = await spawn(sys.executable, "-I", "-c", "import time; time.sleep(15)", **options)
        children.append(proc)
        ready.set()
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", hang)
    cleanup = AsyncMock(wraps=client.ssh.end_client_settled)
    monkeypatch.setattr(client.remote, "end_client_settled", cleanup)
    monkeypatch.setattr(client.ssh, "end_client_settled", cleanup)
    command = WindowsRead("read", 100) if phase == "read" else "true"
    task = asyncio.create_task(transport.run_windows_command(target, command, timeout=10))
    try:
        await asyncio.wait_for(ready.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        proc, = children
        cleanup.assert_awaited_once_with(proc)
        assert proc.returncode is not None and proc.stdin.is_closing()
    finally:
        for proc in children:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
