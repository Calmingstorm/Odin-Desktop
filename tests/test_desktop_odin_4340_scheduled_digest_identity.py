"""Scheduled digest host probes retain schedule identity and failures."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.tools import ToolResult
from tests.fakes import make_bot


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return make_bot()


def _wire_domain_stubs(bot, aliases, dispatch):
    events = bot.scheduled_events
    events._host_registry = SimpleNamespace(active_aliases=lambda: aliases)
    events._get_channel = lambda _channel_id: SimpleNamespace(id="55", send=AsyncMock())
    events._tool_executor.check_permission = lambda *_args: ""
    events._tool_loop.dispatch_loop_tool_inner = dispatch
    events._audit.log_execution = AsyncMock()
    return events


_LINUX_PROBES = ["df -h --exclude-type=tmpfs --exclude-type=devtmpfs", "free -h"]
_MACOS_PROBES = [
    "df -h -I -l -T nodevfs,autofs",
    "t=$(top -l 1 -n 0) && printf '%s\\n' \"$t\" | grep '^PhysMem' && sysctl vm.swapusage",
]


def _collecting(bot, aliases):
    collected = []

    async def dispatch(name, tool_input, _proxy, _user_id):
        collected.append((tool_input["host"], tool_input["command"]))
        return ToolResult(output="ok", ok=True, tool_name=name)

    return _wire_domain_stubs(bot, aliases, dispatch), collected


def _expected(per_host):
    return sorted((host, command) for host, probes in per_host for command in probes)


@pytest.mark.parametrize(("top_body", "sysctl_body", "exit_ok", "expected_out"), [
    ("echo 'Load Avg: 1'; echo 'PhysMem: 9G used.'", "echo 'vm.swapusage: 0M'", True,
     "PhysMem: 9G used.\nvm.swapusage: 0M\n"),
    # top fails after printing a PhysMem line: a pipeline would report only grep's success.
    ("echo 'PhysMem: 9G used.'; return 7", "echo 'vm.swapusage: 0M'", False, ""),
    ("echo 'Load Avg: 1'", "echo 'vm.swapusage: 0M'", False, ""),
    ("echo 'PhysMem: 9G used.'", "return 3", False, "PhysMem: 9G used.\n"),
])
def test_macos_memory_probe_fails_when_any_part_fails(top_body, sysctl_body, exit_ok, expected_out):
    import subprocess

    from src.discord.scheduled_events import _DIGEST_PROBES

    stubs = f"top() {{ {top_body}; }}; sysctl() {{ {sysctl_body}; }}; "
    result = subprocess.run(
        ["sh", "-c", stubs + _DIGEST_PROBES["macos"][1]],
        capture_output=True, text=True, timeout=10,
    )
    assert (result.returncode == 0) is exit_ok
    assert result.stdout == expected_out
