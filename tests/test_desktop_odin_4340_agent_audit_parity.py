"""Audit-only agent parity: real persistence, unchanged execution outcomes."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.agents.manager import AgentInfo
from src.agents.tool_cycle import execute_cycle
from src.audit.logger import AuditLogger
from src.audit.tool_context import _pending_observers, agent_tool_context
from src.discord.tool_loop import ToolLoopRunner
from src.tools.result_validator import ToolResult

# Bounds for waits in these tests. Durable audit appends fsync the file and its
# directory, so waits on them are disk-bound on a loaded CI machine
# (DISK_BOUND). A call that must not wait for a stalled audit observer is
# checked with NO_WAIT_BOUND: each stalled observer is released only after the
# checked call returns, so a call that waited would never finish and the bound
# still fails it. Neither is a speed limit.
DISK_BOUND = 30
NO_WAIT_BOUND = 5


def harness(tmp_path, result="ok", error=None):
    runner = object.__new__(ToolLoopRunner)
    runner._audit = AuditLogger(str(tmp_path / "audit.jsonl"))
    runner.dispatch_loop_tool_inner = AsyncMock(return_value=result, side_effect=error)
    proxy = SimpleNamespace(
        channel=SimpleNamespace(id="c"), author=SimpleNamespace(display_name="User")
    )
    agent = AgentInfo(
        id="a",
        label="worker " + "x" * 300,
        goal="test",
        channel_id="c",
        requester_id="u",
        requester_name="User",
        parent_id="p",
        root_id="root",
        turn_id="origin",
    )
    agent.iteration_count = 3
    return runner, proxy, agent


async def invoke(runner, proxy, agent, tool="run_script", arguments=None):
    results = []

    async def execute(name, arguments):
        return await runner.dispatch_loop_tool(name, arguments, proxy, "u")

    await execute_cycle(
        agent,
        [
            {
                "id": "call-1",
                "name": tool,
                "input": arguments
                or {
                    "host": "localhost",
                    "script": "private shell body",
                    "nested": [
                        {
                            "api_key": "never-store-me",
                            "authorization": "Bearer never-store-either",
                        }
                    ],
                },
            }
        ],
        execute,
        results,
        timeouts={},
        default_timeout=5,
    )
    if _pending_observers:
        await asyncio.shield(asyncio.gather(*list(_pending_observers), return_exceptions=True))
    return results


@pytest.mark.parametrize("boundary", ["start", "execution", "terminal"])
async def test_cancellation_during_durable_audit_keeps_terminal_pair(tmp_path, boundary):
    runner, proxy, agent = harness(tmp_path)
    original = runner._audit._append_durable
    entered, release = asyncio.Event(), asyncio.Event()

    async def append(batch):
        entry = batch[0].data
        kind = entry.get("type", "execution")
        target = {"start": "loop_tool_start", "execution": "execution", "terminal": "loop_tool"}
        if kind == target[boundary]:
            entered.set()
            await release.wait()
        await original(batch)

    runner._audit._append_durable = append
    task = asyncio.create_task(invoke(runner, proxy, agent))
    await asyncio.wait_for(entered.wait(), DISK_BOUND)
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, DISK_BOUND)
    if _pending_observers:
        await asyncio.wait_for(asyncio.gather(*list(_pending_observers)), DISK_BOUND)
    entries = list(reversed(await runner._audit.search()))
    assert [entry.get("type", "execution") for entry in entries] == [
        "loop_tool_start",
        "execution",
        "loop_tool",
    ]
    assert len({entry["call_id"] for entry in entries}) == 1
    assert runner.dispatch_loop_tool_inner.await_count == 1
    assert entries[1]["status"] == entries[2]["metadata"]["status"] == "succeeded"


async def test_dispatch_preserves_input_and_result_identity(tmp_path):
    raw = ToolResult(output="exact\nbytes", ok=True)
    runner, proxy, agent = harness(tmp_path, raw)
    arguments = {"script": "sensitive input", "nested": {"token": "fixture-only"}}
    with agent_tool_context(agent, {"id": "same-call"}):
        returned = await runner.dispatch_loop_tool("run_script", arguments, proxy, "u")
    assert returned is raw
    assert runner.dispatch_loop_tool_inner.call_args.args[1] is arguments
    assert arguments == {"script": "sensitive input", "nested": {"token": "fixture-only"}}
    assert returned.output == "exact\nbytes"
    # Loop teardown can no longer rely on cancelled writers waiting for disk.
    await asyncio.wait_for(asyncio.gather(*list(_pending_observers)), DISK_BOUND)


async def test_stop_does_not_wait_for_hung_terminal_observer(tmp_path):
    runner, proxy, agent = harness(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    original = runner._audit.log_execution

    async def blocked(**kwargs):
        entered.set()
        await release.wait()
        await original(**kwargs)

    runner._audit.log_execution = blocked
    task = asyncio.create_task(invoke(runner, proxy, agent))
    await asyncio.wait_for(entered.wait(), DISK_BOUND)
    task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, NO_WAIT_BOUND)
        assert _pending_observers
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(*list(_pending_observers)), DISK_BOUND)
    assert len(await runner._audit.search()) == 3


async def test_search_audit_renders_rich_agent_execution_with_limit(tmp_path):
    from src.discord.native_tools.knowledge import KnowledgeTools
    from src.usage.rollup import UsageRollup

    runner, proxy, agent = harness(tmp_path)
    await invoke(runner, proxy, agent)
    tools = SimpleNamespace(audit=runner._audit)
    text = await KnowledgeTools._handle_search_audit(tools, {"limit": 1})
    assert "(1 call)" in text
    assert '"agent_id": "a"' in text
    assert '"originating_turn_id": "origin"' in text
    assert "<shell command: 18 bytes>" in text
    assert "private shell body" not in text
    assert "never-store" not in text
    entries = await runner._audit.search(include_agent_events=False, limit=1)
    assert len(entries) == 1 and "type" not in entries[0]
    for entry in await runner._audit.search():
        assert UsageRollup._tool_fact(json.dumps(entry).encode()) is None


@pytest.mark.parametrize("stop", [False, True])
async def test_stalled_start_audit_never_blocks_dispatch_completion_or_stop(tmp_path, stop):
    runner, proxy, agent = harness(tmp_path)
    audit_entered, release_audit, tool_entered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_append = runner._audit._append_durable

    async def blocked_append(batch):
        if batch[0].data.get("type") == "loop_tool_start":
            audit_entered.set()
            await release_audit.wait()
        await original_append(batch)

    async def tool(*args):
        tool_entered.set()
        await audit_entered.wait()
        if stop:
            await asyncio.Event().wait()
        return "unchanged result"

    runner._audit._append_durable = blocked_append
    runner.dispatch_loop_tool_inner = tool

    async def dispatch():
        with agent_tool_context(agent, {"id": "blocked-start"}):
            return await runner.dispatch_loop_tool("read_file", {}, proxy, "u")

    task = asyncio.create_task(dispatch())
    try:
        await asyncio.wait_for(tool_entered.wait(), NO_WAIT_BOUND)
        await asyncio.wait_for(audit_entered.wait(), NO_WAIT_BOUND)
        if stop:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, NO_WAIT_BOUND)
        else:
            assert await asyncio.wait_for(task, NO_WAIT_BOUND) == "unchanged result"
        assert not release_audit.is_set()
        assert _pending_observers
    finally:
        release_audit.set()
        await asyncio.wait_for(asyncio.gather(*list(_pending_observers)), DISK_BOUND)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    records = list(reversed(await runner._audit.search()))
    assert [entry.get("type", "execution") for entry in records] == [
        "loop_tool_start",
        "execution",
        "loop_tool",
    ]
    assert records[1]["status"] == ("cancelled" if stop else "succeeded")


