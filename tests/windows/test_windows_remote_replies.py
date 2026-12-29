"""Remote validation from Windows, with only the SSH client standing in for the wire."""
from __future__ import annotations

import asyncio
import functools
import json
import re

from src.desktop.platform import windows_ssh
from src.desktop.platform.windows_tools import exec_command, handle_validate_action
from src.tools.hosts import HostRegistry
from tests.windows.test_windows_ssh import FakeProcess, executor
from tests.windows.test_windows_validate import validator


async def _check(monkeypatch, command, *, body, code=0, **comparison):
    """A login prints on both pipes. None means the shell never printed the boundary."""
    calls = []

    async def spawn(*argv, **options):
        calls.append((argv, options))
        stdout = b"Welcome"
        if body is not None:
            marker = re.search(r"odin-reply-[0-9a-f]{32}", argv[-1])
            assert marker is not None
            stdout += f"\n{marker[0]}\n{body}".encode()
        client = FakeProcess(code, lines=[stdout])
        client.stderr = asyncio.StreamReader()
        client.stderr.feed_data(b"stty: no terminal\r\n")
        client.stderr.feed_eof()
        return client

    monkeypatch.setattr(windows_ssh, "openssh", lambda name: f"{name}.exe")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    tool = validator([])
    tool.config = executor().config
    tool.config.ssh_retry.max_retries = 2
    target = ("192.0.2.10", "u", "linux")
    tool._acquire_host = lambda alias: HostRegistry.unmanaged_lease(alias, target)
    tool._exec_command = functools.partial(exec_command, tool)
    check = dict(type="command", host="server", target=command, **comparison)
    text = await handle_validate_action(tool, {"checks": [check], "format": "json"})
    [(argv, options)] = calls  # A foreground check must never be sent twice.
    assert argv[-2] == "u@192.0.2.10" and command in argv[-1]
    assert "exec 2>&1" in argv[-1]  # The remote command's stderr belongs in its reply.
    assert options["stdout"] == options["stderr"] == asyncio.subprocess.PIPE
    return json.loads(text)["checks"][0]


async def test_check_compares_only_the_reply_not_login_output(monkeypatch):
    result = await _check(monkeypatch, "printf ready", body="ready", compare="equals",
                          expected="ready")
    assert (result["status"], result["observed"]) == ("pass", "ready")


async def test_check_keeps_the_commands_own_diagnostic_and_exit(monkeypatch):
    result = await _check(monkeypatch, "printf denied >&2; exit 17", body="denied", code=17)
    assert (result["status"], result["error"]) == ("fail", "exit 17: denied")


async def test_silent_success_needs_a_boundary_even_with_exit_zero(monkeypatch):
    settled = await _check(monkeypatch, "true", body="")
    assert (settled["status"], settled["observed"]) == ("pass", "")
    missing = await _check(monkeypatch, "true", body=None)
    assert missing["status"] == "error"
    assert missing["observed"] == "Welcome\nstty: no terminal"


async def test_ambiguous_exit_is_not_a_successful_nonzero_check(monkeypatch):
    result = await _check(monkeypatch, "printf ran; exit 255", body="ran", code=255,
                          compare="exit_nonzero")
    assert result["status"] == "error"
    assert result["observed"] == "Welcome\nran\nstty: no terminal"
    assert result["error"].strip() == result["observed"]
