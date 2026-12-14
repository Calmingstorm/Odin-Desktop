"""Odin 4.31.0 (PR #796, #778) on Desktop: the digest's probes follow each target's declared OS.

Odin's three new cases in tests/test_scheduled_digest_identity.py build his Discord bot; that suite
waits for Phase 2 in Desktop (maintenance/phase2-suite-map.json). These run the same cases on the
real digest collector and OS lookup (ScheduledEventHandlers._format_digest_raw and _declared_os),
with the scheduled tool call replaced by a collector: what they prove is which probe each host gets.
"""
from types import MethodType, SimpleNamespace

from src.config.schema import ToolHost
from src.discord.scheduled_events import ScheduledEventHandlers
from src.tools import ToolResult

_LINUX_PROBES = ["df -h --exclude-type=tmpfs --exclude-type=devtmpfs", "free -h"]
_MACOS_PROBES = [
    "df -h -I -l -T nodevfs,autofs",
    "t=$(top -l 1 -n 0) && printf '%s\\n' \"$t\" | grep '^PhysMem' && sysctl vm.swapusage",
]


def _collecting(aliases):
    collected = []

    async def execute(name, tool_input, _channel, _requester_id, _requester_name):
        collected.append((tool_input["host"], tool_input["command"]))
        return ToolResult(output="ok", ok=True, tool_name=name)

    events = SimpleNamespace(
        _host_registry=SimpleNamespace(active_aliases=lambda: aliases),
        _get_config=lambda: None, _execute_scheduled_tool=execute,
    )
    events._declared_os = MethodType(ScheduledEventHandlers._declared_os, events)
    events._format_digest_raw = MethodType(ScheduledEventHandlers._format_digest_raw, events)
    return events, collected


def _expected(per_host):
    return sorted((host, command) for host, probes in per_host for command in probes)


async def test_digest_probes_follow_each_registry_targets_declared_os():
    # #778: stock macOS has no `df --exclude-type` and no `free`.
    aliases = ("mac", "srv", "odd", "bare", "gone")
    events, collected = _collecting(aliases)
    targets = {
        "mac": SimpleNamespace(os="macos"),
        "srv": SimpleNamespace(os="linux"),
        "odd": SimpleNamespace(os="plan9"),
        "bare": SimpleNamespace(),
    }
    events._host_registry = SimpleNamespace(active_aliases=lambda: aliases, get=targets.get)

    _raw, failed, total = await events._format_digest_raw({"requester_id": None}, "55")

    assert sorted(collected) == _expected([
        ("mac", _MACOS_PROBES), ("srv", _LINUX_PROBES), ("odd", _LINUX_PROBES),
        ("bare", _LINUX_PROBES), ("gone", _LINUX_PROBES),
    ])
    assert failed == []
    assert total == 10


async def test_registry_without_a_lookup_keeps_the_linux_probes():
    events, collected = _collecting(("srv",))

    await events._format_digest_raw({"requester_id": None}, "55")

    assert sorted(collected) == _expected([("srv", _LINUX_PROBES)])


async def test_legacy_hosts_config_is_read_only_without_a_registry():
    events, collected = _collecting(())
    events._host_registry = None
    hosts = {
        "mac": ToolHost(address="192.0.2.10", os="macos"),
        "srv": ToolHost(address="192.0.2.11"),
    }
    events._get_config = lambda: SimpleNamespace(tools=SimpleNamespace(hosts=hosts))

    await events._format_digest_raw({"requester_id": None}, "55")

    assert sorted(collected) == _expected([("mac", _MACOS_PROBES), ("srv", _LINUX_PROBES)])
