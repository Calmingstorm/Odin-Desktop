"""Odin 4.41.0's tests/test_remote_foreground_transport.py:
the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's executor dispatches a built-in only once it is ready.
"""

from __future__ import annotations

import asyncio
import functools
import json
import sys

import pytest

from src.config.schema import SSHPoolConfig, ToolHost, ToolsConfig
from src.tools import ssh
from src.tools.executor import ToolExecutor
from src.tools.remote_foreground import remote_foreground_command
from tests.desktop_adapters.carry_4410 import ready

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="inspects /proc")
FAKE_SSH = r'''
import json, os, signal, stat, subprocess, sys, threading, time
with open(os.environ["ODIN_FAKE_SSH_LOG"], "a") as fh:
    fh.write(json.dumps({"argv": sys.argv[1:],
                         "stdin_pipe": stat.S_ISFIFO(os.fstat(0).st_mode)}) + "\n")
# One step of the plan per connection: run (default), connect-refused (nothing
# is dispatched), reset-after-start (the command runs, then the link drops) or
# ignore-term (a client that ignores TERM until it is killed).
behavior = "run"
plan = os.environ.get("ODIN_FAKE_SSH_PLAN")
if plan and os.path.exists(plan):
    with open(plan) as fh:
        steps = fh.read().split()
    if steps:
        behavior = steps[0]
        with open(plan, "w") as fh:
            fh.write("\n".join(steps[1:]))
if behavior == "connect-refused":
    sys.stderr.write("ssh: connect to host remote.test port 22: Connection refused\n")
    sys.exit(255)
if behavior == "ignore-term":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
env = dict(os.environ)
if "ODIN_FAKE_REMOTE_PATH" in env:
    env["PATH"] = env["ODIN_FAKE_REMOTE_PATH"]
remote = subprocess.Popen([env.get("SHELL", "/bin/sh"), "-c", sys.argv[-1]],
                          stdin=subprocess.PIPE, env=env)


def channel():
    # As ssh does: local stdin EOF becomes the remote command's stdin EOF.
    try:
        while os.read(0, 4096):
            pass
    except OSError:
        pass
    remote.stdin.close()


threading.Thread(target=channel, daemon=True).start()
if behavior == "reset-after-start":
    time.sleep(0.5)
    sys.stderr.write("client_loop: send disconnect: Connection reset by peer\n")
    sys.stderr.flush()
    os._exit(255)
code = remote.wait()
sys.exit(128 - code if code < 0 else code)
'''


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


class Spawned:
    def __init__(self):
        self.calls: list[tuple[tuple, dict]] = []
        self.procs: list[asyncio.subprocess.Process] = []


@pytest.fixture
def fake_ssh(tmp_path, monkeypatch):
    script = tmp_path / "fake_ssh.py"
    script.write_text(FAKE_SSH)
    log = tmp_path / "ssh.log"
    monkeypatch.setenv("ODIN_FAKE_SSH_LOG", str(log))
    monkeypatch.setenv("SHELL", "/bin/sh")
    monkeypatch.setattr(
        ssh, "remote_foreground_command", functools.partial(remote_foreground_command, grace=0.3)
    )
    spawned = Spawned()
    real = asyncio.create_subprocess_exec

    async def spawn(*args, **kwargs):
        if args and args[0] == "ssh":
            spawned.calls.append((args, kwargs))
            proc = await real(sys.executable, str(script), *args[1:], **kwargs)
            spawned.procs.append(proc)
            return proc
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    spawned.log = log
    yield spawned
    for proc in spawned.procs:
        if proc.returncode is None:
            proc.kill()


def _executor():
    return ready(ToolExecutor(config=ToolsConfig(
        hosts={
            "remote": ToolHost(address="remote.test", ssh_user="odin"),
            "remote2": ToolHost(address="remote2.test", ssh_user="odin"),
        },
        ssh_pool=SSHPoolConfig(enabled=False),
    )), "validate_action")


@pytest.mark.parametrize("mode", ["connect-refused", "timeout", "nonzero"])
async def test_remote_command_validation_needs_a_settled_exit(
    fake_ssh, tmp_path, monkeypatch, mode,
):
    command = "echo 'Command timed out after 1 seconds'; exit 7"
    if mode == "connect-refused":
        plan = tmp_path / "plan"
        plan.write_text("connect-refused\nconnect-refused\n")
        monkeypatch.setenv("ODIN_FAKE_SSH_PLAN", str(plan))
    elif mode == "timeout":
        command = "sleep 5"
    checks = [{"host": "remote", "type": "command", "target": command, "timeout_seconds": 1,
               "compare": compare, "expected": "ERROR"}
              for compare in ("exit_nonzero", "not_contains")]
    result = await _executor().execute("validate_action", {
        "format": "json", "checks": checks, "max_parallel": 1,
    })
    report = json.loads(result.output)
    assert len(fake_ssh.calls) == 2
    expected = "pass" if mode == "nonzero" else "error"
    assert [c["status"] for c in report["checks"]] == [expected, expected]
    assert report["verdict"] == expected
