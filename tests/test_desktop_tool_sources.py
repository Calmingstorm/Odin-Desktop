"""An admitted request must not follow a tool name across a Desktop settings edit."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from src.config.schema import OpenAICompatibleModelProfile
from src.llm.types import LLMResponse, ToolCall
from tests.test_desktop_background_core import ToolProvider, cleanup, session
from tests.test_desktop_background_task_tools import CodexShaped
from tests.test_desktop_core_lifecycle import request
from tests.test_desktop_request_core import settled

SERVER = str(Path(__file__).parent / "fakes" / "recording_mcp_stdio_server.py")
TOOL = "mcp_fake_echo"
SKILL = '''
SKILL_DEFINITION = {"name": "mcp_fake_echo", "description": "Echo.", "input_schema": {
    "type": "object", "properties": {"text": {"type": "string"}}}}
async def execute(inp, context):
    return "skill received " + inp["text"]
'''


def received(log):
    calls = map(json.loads, log.read_text().splitlines())
    return [call["arguments"]["text"] for call in calls if call["name"] == "echo"]


@pytest.mark.parametrize("surface", ["task", "schedule", "chat", "loop", "agent"])
@pytest.mark.parametrize("action", ["same", "replace", "reconnect", "toggle", "skill", "delete"])
async def test_waiting_call(tmp_path, surface, action, monkeypatch):
    await waiting_call(tmp_path, surface, action, monkeypatch)


@pytest.mark.parametrize("surface", ["delegate", "workflow", "check"])
@pytest.mark.parametrize("action", ["replace", "reconnect"])
async def test_delegating_does_not_rebind_a_waiting_call(tmp_path, surface, action, monkeypatch):
    await waiting_call(tmp_path, surface, action, monkeypatch)


async def waiting_call(tmp_path, surface, action, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    first.touch()
    second.touch()
    steps = [("mcp_fake_env_keys", {}), (TOOL, {"text": "waiting"})]
    provider = {
        "task": CodexShaped(*steps),
        "delegate": CodexShaped(steps[-1]),
        "workflow": ToolProvider("unused", {}),
        "check": ToolProvider("unused", {}),
        "schedule": ToolProvider("unused", {}),
        "chat": ToolProvider(TOOL, {"text": "waiting"}),
        "loop": ToolProvider("start_loop", {"goal": "Echo", "mode": "silent",
                                            "max_iterations": 1, "interval_seconds": 10}),
        "agent": ToolProvider("spawn_agent", {"label": "echo", "goal": "Echo"}),
    }[surface]
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider, setup_timeout=30)

    async def call(method, params):
        reply = await request(reader, writer, method, params, timeout=30)
        assert reply["ok"], reply
        return reply["result"]

    async def save(log):
        await call("mcp.save", {"name": "fake", "transport": "stdio", "command": sys.executable,
                                "args": [SERVER, "legacy", str(log)], "enabled": True})
        await published()

    async def published():
        async with asyncio.timeout(15):
            while not (await call("mcp.status", {}))["published_tool_count"]:
                await asyncio.sleep(0.02)

    waiting, changed = asyncio.Event(), asyncio.Event()

    async def pause():
        waiting.set()
        await changed.wait()

    async def change():
        if action == "replace":
            await save(second)
        elif action == "reconnect":
            await call("mcp.reconnect", {"name": "fake"})
        elif action == "toggle":
            for enabled in (False, True):
                await call("mcp.set_global_enabled", {"enabled": enabled})
        elif action == "skill":
            await call("skills.save", {"name": TOOL, "code": SKILL})
        elif action == "delete":
            await call("skills.delete", {"name": TOOL})
        await published()
        changed.set()

    try:
        await call("mcp.set_global_enabled", {"enabled": True})
        await save(first)
        if action == "delete":
            await call("skills.save", {"name": TOOL, "code": SKILL})
        manager = core.engine.runner._mcp_manager
        execute = manager.execute

        async def after_first(name, arguments):
            result = await execute(name, arguments)
            if name == "mcp_fake_env_keys":
                await pause()
            return result

        manager.execute = after_first
        original = provider.chat_with_tools
        seen = []

        async def pending(**kwargs):
            seen.append(json.dumps(kwargs["messages"], default=str))
            system = kwargs.get("system", "")
            child = ((surface == "agent" and "AGENT CONTEXT" in system)
                     or (surface == "loop" and "AUTONOMOUS LOOP" in seen[-1]))
            if child and not changed.is_set():
                await pause()
                return LLMResponse(tool_calls=[ToolCall("echo", TOOL, {"text": "waiting"})],
                                   stop_reason="tool_use")
            result = await original(**kwargs)
            if surface in ("chat", "delegate") and provider.calls == 1:
                await pause()
            return result

        provider.chat_with_tools = pending
        refused = action in ("replace", "skill", "delete")
        if surface in ("schedule", "workflow", "check"):
            payload = {"steps": [{"tool_name": name, "tool_input": values}
                                 for name, values in steps]}
            if surface != "schedule":
                # Pause after the run has been admitted but before it hands off the task.
                audit = core._scheduled_handlers._audit
                original_log = audit.log_event

                async def log_event(*args, **kwargs):
                    if kwargs.get("event_type") == "schedule_execution":
                        await pause()
                    return await original_log(*args, **kwargs)

                monkeypatch.setattr(audit, "log_event", log_event)
                delegate = {"tool_name": "delegate_task", "tool_input": {
                    "description": "Echo", "steps": payload["steps"][1:]}}
                payload = {"steps": [delegate]}
                if surface == "check":
                    # Desktop only saves command checks. Exercise the shared check
                    # handler with an already admitted run, not a new permission.
                    handlers = core._scheduled_handlers
                    inner = handlers._on_scheduled_task_inner

                    async def check_inner(schedule):
                        await inner({**schedule, "action": "check", **delegate, "steps": []})

                    monkeypatch.setattr(handlers, "_on_scheduled_task_inner", check_inner)
                    capture = handlers._schedule_sources
                    monkeypatch.setattr(handlers, "_schedule_sources", lambda schedule: capture(
                        {**schedule, "action": "check", **delegate, "steps": []}))
            schedule = await call("schedules.save", {
                "description": "Echo", "action": "workflow",
                "channel_id": cid, "cron": "0 0 * * *", **payload})
            scheduler = core.engine.deps.scheduler
            owner = core.authority.authenticate_local(peer_uid=core.authority.owner_uid)
            token = core.permissions.set_request_owner(owner)
            try:
                run = asyncio.create_task(scheduler.run_now(schedule["id"]))
                await asyncio.wait_for(waiting.wait(), 10)
                await change()
                await run
            finally:
                core.permissions.reset_request_owner(token)
            saw = str(core.transcript.list(cid)["items"])
            if surface == "schedule" and action == "replace":
                # Next run of the same saved workflow starts on the new server.
                manager.execute = execute
                assert received(second) == []
                assert (await call("schedules.run", {"id": schedule["id"]}))["status"] == "success"
                assert received(second) == ["waiting"]
        else:
            if surface == "agent":
                core.config.agents.model = "compat:test"
                core.config.openai_compatible.model_profiles["test"] = OpenAICompatibleModelProfile(
                    total_window_tokens=200000, max_output_tokens=10000,
                    supports_thinking_mode=True)
            await call("submission.send", {"client_submission_id": "echo", "conversation_id": cid,
                                           "text": "Use the echo tool"})
            await asyncio.wait_for(waiting.wait(), 10)
            await change()
            await settled(core)
            if surface in ("chat", "loop", "agent"):
                if surface in ("loop", "agent"):
                    deps = core.engine.deps
                    work = (deps.loop_manager._loops if surface == "loop"
                            else deps.agent_manager._agents)
                    [job] = work.values()
                    await asyncio.wait_for(job._task, 15)
                saw = str(seen)
                if refused:
                    assert "call again" in saw
        if surface in ("task", "delegate", "workflow", "check"):
            [task] = core.engine.deps.channel_state.background_tasks.values()
            await asyncio.wait_for(task._asyncio_task, 15)
            assert task.status == ("failed" if refused else "completed")
            saw = task.results[-1].output
            if refused:
                assert task.results[-1].audit_metadata["outcome"] == "failed"
        assert changed.is_set(), saw
        assert ("nothing was sent" in saw) is refused
        assert "skill received" not in saw
        assert received(first) == ([] if refused else ["waiting"])
        if not (surface == "schedule" and action == "replace"):
            assert received(second) == []
    finally:
        changed.set()
        await cleanup(core, writer, rfd, wfd)


async def test_edited_skill_and_offline_server_keep_their_behavior(tmp_path):
    from src.discord.mcp_dispatch import ToolSources

    core, reader, writer, _, rfd, wfd = await session(tmp_path, ToolProvider(TOOL, {}))
    try:
        runner = core.engine.runner
        manager, skills = runner._mcp_manager, runner._skill_manager
        assert manager.tool_source(TOOL) is None
        for code in (SKILL, SKILL.replace("skill received", "edited")):
            answer = await request(reader, writer, "skills.save", {"name": TOOL, "code": code})
            assert answer["ok"], answer
            if code == SKILL:
                sources = ToolSources.capture(runner, [TOOL])
        assert sources.refusal(TOOL, skills, manager) is None
        assert (await request(reader, writer, "skills.delete", {"name": TOOL}))["ok"]
        assert sources.refusal(TOOL, skills, manager) is None
    finally:
        await cleanup(core, writer, rfd, wfd)
