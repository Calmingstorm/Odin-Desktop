"""A delegated task runs the tools its conversation has: skills and MCP tools too (Odin 4.41.1).

With a Codex model every step that named one failed with "selects unknown tool": the task looked
for the conversation's tools where nothing had ever put them. These tests go through the real
core, a real skill and a real MCP server.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.discord.background_task import run_background_task
from src.llm.strict_tool_adapter import compile_catalog
from src.tools.output_authorization import request_tool_scope
from src.tools.registry import TOOLS
from tests.desktop_adapters.carry_4410 import background_task
from tests.test_desktop_background_core import ToolProvider, cleanup, session
from tests.test_desktop_core_lifecycle import request
from tests.test_desktop_request_core import settled

COUNT_SKILL = '''
SKILL_DEFINITION = {"name": "count_to", "description": "Count to a number.", "input_schema": {
    "type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]}}
async def execute(inp, context):
    await context.post_message(f"counted to {inp['count']}")
    return "done"
'''

WAIT_SKILL = '''
import asyncio
from pathlib import Path
SKILL_DEFINITION = {"name": "wait_for_file", "description": "Wait for a file.", "input_schema": {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}
async def execute(inp, context):
    while not Path(inp["path"]).exists():
        await asyncio.sleep(0.02)
    return "it is there"
'''


def as_codex_sends(tools, steps):
    """The arguments as they leave a Codex request: checked against its tools, and marked so.
    Codex sends every field, null for one it leaves out."""
    adapter = compile_catalog(tools)
    schema = next(t["parameters"] for t in adapter.wire_tools if t["name"] == "delegate_task")
    unset = dict.fromkeys(schema["properties"]["steps"]["items"]["properties"])
    return adapter.accept("delegate_task", {
        **dict.fromkeys(schema["properties"]),
        "description": "count",
        "steps": [{**unset, "tool_name": name,
                   "tool_input": None if tool_input is None else json.dumps(tool_input)}
                  for name, tool_input in steps],
    })


class CodexShaped(ToolProvider):
    """Answers with one delegate_task call, made from the tools of the request it is given."""

    def __init__(self, *steps):
        super().__init__("delegate_task", None)
        self.steps = steps

    async def chat_with_tools(self, **kwargs):
        if self.calls == 0:
            self.values = as_codex_sends(kwargs["tools"], self.steps)
        return await super().chat_with_tools(**kwargs)


async def delegated(tmp_path, *steps, before, after_first_step=None):
    """The finished task of one chat request, and the texts its conversation got."""
    core, reader, writer, cid, rfd, wfd = await session(
        tmp_path, CodexShaped(*steps), setup_timeout=30)
    try:
        async def call(method, params):
            answer = await request(reader, writer, method, params, timeout=30)
            assert answer["ok"], answer
            return answer["result"]

        await before(core, call)
        await call("submission.send", {
            "client_submission_id": "count", "conversation_id": cid, "text": "Count for me"})
        tasks = core.engine.deps.channel_state.background_tasks
        async with asyncio.timeout(10):
            while not tasks and core.requests._tasks:
                await asyncio.sleep(0.01)
            assert tasks, [row["text"] for row in core.transcript.list(cid)["items"]]
            [task] = tasks.values()
            if after_first_step is not None:
                while not task.results:
                    await asyncio.sleep(0.01)
                await after_first_step(call)
        await settled(core)  # the request is done when its task is
        assert task.status != "running"
        return task, [row["text"] for row in core.transcript.list(cid)["items"]]
    finally:
        await cleanup(core, writer, rfd, wfd)


async def add_skill(_core, call):
    await call("skills.save", {"name": "count_to", "code": COUNT_SKILL})


async def add_mcp_server(_core, call):
    server = str(Path(__file__).parent / "fakes" / "mcp_stdio_server.py")
    await call("mcp.set_global_enabled", {"enabled": True})
    await call("mcp.save", {"name": "fake", "transport": "stdio", "command": sys.executable,
                            "args": [server, "legacy"], "enabled": True})
    async with asyncio.timeout(15):
        while (await call("mcp.status", {}))["published_tool_count"] == 0:
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("step", [
    ("count_to", {"count": 3}),
    ("invoke_skill", {"name": "count_to", "input": {"count": 3}}),
], ids=["by name", "invoke_skill"])
async def test_a_delegated_task_runs_a_skill(tmp_path, step):
    task, texts = await delegated(tmp_path, step, before=add_skill)
    assert [(r.status, r.output) for r in task.results] == [("ok", "done")]
    assert task.status == "completed"
    assert "counted to 3" in texts


async def test_a_delegated_task_runs_an_mcp_tool(tmp_path):
    task, _ = await delegated(
        tmp_path, ("mcp_fake_echo", {"text": "hi"}), ("mcp_fake_echo", None),
        before=add_mcp_server)
    assert [(r.status, r.output) for r in task.results] == [("ok", "echo: hi"), ("ok", "echo: ")]


async def test_a_skill_deleted_while_the_task_runs_is_not_run_again(tmp_path):
    deleted = tmp_path / "deleted"

    async def add_both_skills(core, call):
        await add_skill(core, call)
        await call("skills.save", {"name": "wait_for_file", "code": WAIT_SKILL})

    async def delete_the_skill(call):
        await call("skills.delete", {"name": "count_to"})
        deleted.touch()

    task, texts = await delegated(
        tmp_path, ("count_to", {"count": 1}), ("wait_for_file", {"path": str(deleted)}),
        ("count_to", {"count": 2}), before=add_both_skills, after_first_step=delete_the_skill)
    assert [r.status for r in task.results] == ["ok", "ok", "error"]
    assert "unknown tool 'count_to'" in task.results[2].output
    assert "counted to 1" in texts and "counted to 2" not in texts


async def test_the_final_input_is_checked_against_the_skills_own_schema(tmp_path):
    # What {prev_output} becomes is known only when the step runs.
    task, texts = await delegated(
        tmp_path, ("count_to", {"count": 1}), ("count_to", {"count": "{prev_output}"}),
        before=add_skill)
    assert [r.status for r in task.results] == ["ok", "error"]
    assert "invalid input for selected tool at count" in task.results[1].output
    assert [text for text in texts if text.startswith("counted")] == ["counted to 1"]


def test_a_step_without_input_names_a_tool_of_the_request():
    with pytest.raises(ValueError, match="step 1 tool_input selects unknown tool 'count_to'"):
        as_codex_sends(TOOLS, [("count_to", None)])
    # What else a step lacks, delegate_task says in its own words: "missing 'command' in ...".
    assert as_codex_sends(TOOLS, [("run_command", None)])["steps"] == [
        {"tool_name": "run_command"}]


@pytest.mark.parametrize("step", [
    {"tool_name": "mcp_fake_echo", "tool_input": {"text": "hi"}},
    {"tool_name": "list_knowledge"},
    {"tool_name": "search_knowledge", "tool_input": {"query": "q"}},
    {"tool_name": "ingest_document", "tool_input": {"source": "s", "content": "c"}},
    {"tool_name": "bulk_ingest_knowledge",
     "tool_input": {"items": [{"type": "file", "path": "notes.md"}]}},
], ids=lambda step: step["tool_name"])
async def test_a_tool_outside_the_requests_limit_is_not_run(tmp_path, monkeypatch, step):
    # The task runs these itself: the executor's own check never sees them.
    monkeypatch.chdir(tmp_path)
    # This executor keeps no output store; nothing here is long enough to need one.
    monkeypatch.setattr("src.tools.runtime_delivery.deliver_runtime_result",
                        lambda _, result, **kwargs: result)
    knowledge, mcp = MagicMock(), MagicMock(execute=AsyncMock())
    executor = MagicMock(check_permission=MagicMock(return_value=None), execute=AsyncMock())
    task, _ = background_task([step])
    limit = request_tool_scope.set(frozenset({"delegate_task"}))
    try:
        await run_background_task(task, executor, MagicMock(), knowledge_store=knowledge,
                                  embedder=MagicMock(), mcp_manager=mcp)
    finally:
        request_tool_scope.reset(limit)
    [result] = task.results
    assert (task.status, result.status) == ("failed", "error")
    assert "Permission denied" in result.output
    assert knowledge.mock_calls == mcp.mock_calls == executor.execute.mock_calls == []
