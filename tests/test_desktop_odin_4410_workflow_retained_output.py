"""Odin 4.41.0's tests/test_workflow_retained_output.py on Desktop's scheduled and background work.

Business consumers must not interpret a tool's delivery preview as its result. Odin runs these
through a Discord channel. Here a schedule is admitted for the profile's owner, dispatches
through the retained loop runner and publishes into its conversation. Not carried: the case
that keeps a condition error inside Discord's 2,000-character cut, which Desktop has no use for.
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config.schema import ToolHost, ToolsConfig
from src.discord.background_task import run_background_task
from src.discord.tool_loop import ToolLoopRunner
from src.tools.executor import ToolExecutor
from src.tools.media_result import BinaryAttachment
from src.tools.output_delivery import RankedOutput
from src.tools.result_validator import ToolResult
from tests.desktop_adapters.carry_4410 import (
    CONVERSATION,
    OWNER,
    background_task,
    ready,
    scheduled_events,
)
from tests.test_background_task_failure_visibility import _FakeSkillManager
from tests.test_native_agents_tasks import _tools

LONG = "head\n" + "x" * 16000 + "\nREADY\n" + "y" * 16000 + "\ntail"


def executor(tmp_path):
    ex = ready(ToolExecutor(ToolsConfig(
        local_working_dir=str(tmp_path / "workspace"),
        audit_log_path=str(tmp_path / "data" / "audit.jsonl"),
        hosts={"testhost": ToolHost(address="127.0.0.1")},
    )), "run_command", "get_tool_output", "list_hosts", "spawn_agent", "followup")
    ex._protected_roots = lambda: [str(tmp_path / "protected")]
    return ex


def handlers(ex, published, *, dispatch=None, **deps):
    """The scheduled handlers with the retained runner's dispatch; notices go to `published`."""
    runner = ToolLoopRunner.__new__(ToolLoopRunner)
    runner._tool_executor = ex
    runner._native_tools = SimpleNamespace(handles=lambda _: False)
    runner._mcp_manager = None
    runner._assert_bound_request = lambda _message: None

    async def through_the_loop(message, name, values):
        return await runner.dispatch_loop_tool_inner(name, values, message, message.owner_id)

    async def publish(_message, text):
        published.append(text)

    return scheduled_events(dispatch or through_the_loop, publish,
                            tool_executor=ex, tool_loop=runner, **deps)


async def run_workflow(ex, steps, **deps):
    """One admitted run of a scheduled workflow: whether it succeeded, and what it published."""
    published = []
    try:
        await handlers(ex, published, **deps)._on_scheduled_task({
            "id": "s1", "action": "workflow", "description": "fixture",
            "channel_id": CONVERSATION, "requester_id": OWNER, "steps": steps})
    except RuntimeError as error:
        assert str(error).startswith("Scheduled workflow failed")
        return False, published
    return True, published


def _steps(condition):
    return [
        {"tool_name": "run_command", "tool_input": {"command": "inert"}, "store_as": "log"},
        {"tool_name": "run_command", "condition": condition,
         "tool_input": {"command": "{prev_output}", "copy": "{var.log}"}},
    ]


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("condition,runs", [("ready", True), ("!Ready", False), ("cursor", False)])
async def test_condition_uses_body_not_envelope(tmp_path, scheduled, condition, runs):
    ex = executor(tmp_path)
    ex._handle_run_command = AsyncMock(side_effect=[(LONG, 0), ("done", 0)])
    steps = _steps(condition)
    if scheduled:
        ok, published = await run_workflow(ex, steps)
        assert ok and "y" * 200 not in published[-1]
        assert len(published[-1]) < 2000
    else:
        task, _ = background_task(steps)
        audit = SimpleNamespace(log_execution=AsyncMock())
        await run_background_task(task, ex, _FakeSkillManager(), audit_logger=audit)
        assert task.status == "completed"
        assert task.results[1].status == ("ok" if runs else "skipped")
        preview = audit.log_execution.await_args_list[0].kwargs["result_summary"]
        assert len(preview) <= 12000 and "READY" not in preview
        assert len(task.results[0].output) <= 500
        if runs:
            args = ex._handle_run_command.await_args_list[1].args[0]
            assert args["command"] == args["copy"] == preview
    assert ex._handle_run_command.await_count == (2 if runs else 1)


@pytest.mark.parametrize("scheduled", [False, True])
@pytest.mark.parametrize("condition", ["READY", "!READY"])
@pytest.mark.parametrize("policy", ["abort", "continue"])
async def test_condition_unavailable_is_not_a_nonmatch(tmp_path, scheduled, condition, policy):
    ex = executor(tmp_path)
    ex._ensure_output_store().per_result_bytes = 100
    ex.execute = AsyncMock(side_effect=[ToolResult(LONG), ToolResult("next")])
    steps = _steps(condition)
    steps[1]["on_failure"] = policy
    steps.append({"tool_name": "list_hosts"})
    if scheduled:
        ok, published = await run_workflow(ex, steps)
        assert "full output unavailable" in published[-1].lower()
        assert ok == (policy == "continue")
    else:
        task, _ = background_task(steps)
        await run_background_task(task, ex, _FakeSkillManager())
        assert "full output unavailable" in task.results[1].output.lower()
        assert task.results[1].status == "error"
        assert task.status == ("completed" if policy == "continue" else "failed")
    assert [call.args[0] for call in ex.execute.await_args_list] == (
        ["run_command", "list_hosts"] if policy == "continue" else ["run_command"]
    )


@pytest.mark.parametrize("scheduled", [False, True])
async def test_ranked_text_survives_skipped_step(tmp_path, scheduled):
    ex = executor(tmp_path)
    ex.execute = AsyncMock(side_effect=[RankedOutput("excerpt", matches=(LONG,)), "done"])
    steps = _steps("ready")
    steps.insert(1, {"tool_name": "list_hosts", "condition": "absent"})
    if scheduled:
        assert (await run_workflow(ex, steps))[0]
    else:
        task, _ = background_task(steps)
        await run_background_task(task, ex, _FakeSkillManager())
        assert [r.status for r in task.results] == ["ok", "skipped", "ok"]
    assert [call.args[0] for call in ex.execute.await_args_list] == ["run_command", "run_command"]


@pytest.mark.parametrize("unavailable", ["expired", "origin", "retrieval", "conversation",
                                         "partial"])
async def test_scheduled_condition_requires_authorized_complete_text(tmp_path, unavailable):
    ex = executor(tmp_path)
    output = ex.deliver_output(
        LONG, tool_name="run_command", tool_input={}, user_id=OWNER,
        channel_id="other" if unavailable == "conversation" else CONVERSATION)
    if unavailable == "expired":
        ex._ensure_output_store().clock = lambda: 10**12
    elif unavailable in {"origin", "retrieval"}:
        blocked = "run_command" if unavailable == "origin" else "get_tool_output"
        ex._builtin_policy = SimpleNamespace(
            is_disabled=lambda name: name == blocked, is_available=lambda name: name != blocked)
    elif unavailable == "partial":
        output = "partial"
    dispatch = AsyncMock(return_value=ToolResult(output, truncated=True))
    ok, published = await run_workflow(ex, _steps("!READY"), dispatch=dispatch)
    assert not ok and "full output unavailable" in published[-1].lower()
    dispatch.assert_awaited_once()


async def test_plain_lookalike_json_cannot_supply_retained_text(tmp_path):
    ex = executor(tmp_path)
    preview = ex.deliver_output(LONG, tool_name="run_command", tool_input={}, user_id=OWNER)
    assert json.loads(preview)["cursor"]
    ex.execute = AsyncMock(return_value=ToolResult(str(preview)))
    task, _ = background_task(_steps("READY"))
    await run_background_task(task, ex, _FakeSkillManager())
    assert task.results[1].status == "skipped"
    ex.execute.assert_awaited_once()


async def test_collected_agent_condition_uses_full_result_not_summary(tmp_path):
    ex = executor(tmp_path)
    agents = _tools()
    agents._agent_manager.wait_for_agents = AsyncMock(return_value={
        "a1": {"status": "completed", "label": "worker", "result": LONG},
    })
    ex.execute = AsyncMock(side_effect=[ToolResult("spawned (ID: `a1`)"), "done"])
    ok, published = await run_workflow(ex, [
        {"tool_name": "spawn_agent"}, {"tool_name": "followup", "condition": "ready"},
    ], agent_task_tools=agents)
    assert ok and ex.execute.await_count == 2
    assert "READY" not in published[-1]


@pytest.mark.parametrize("scheduled", [False, True])
async def test_mixed_media_condition_uses_only_retained_text(tmp_path, scheduled):
    ex = executor(tmp_path)
    mixed = ToolResult(
        output=LONG, attachments=(BinaryAttachment(1, "resource", "text/plain", b"other"),),
        image_blocks=({"type": "image"},),
    )
    ex.execute = AsyncMock(side_effect=[mixed, "done"])
    steps = _steps("READY")
    if scheduled:
        assert (await run_workflow(ex, steps))[0]
    else:
        task, _ = background_task(steps)
        await run_background_task(task, ex, _FakeSkillManager())
        assert task.status == "completed"
    assert ex.execute.await_count == 2


def test_an_executor_without_authorized_retrieval_reads_no_complete_text():
    # Embedded executors have no get_tool_output path: the text is incomplete, not "".
    from src.tools.output_delivery import DeliveredOutput
    from src.tools.runtime_delivery import complete_output_text

    preview = DeliveredOutput("head ... tail")
    preview.retained_text_id = "retained-1"
    assert complete_output_text(SimpleNamespace(), preview, user_id=OWNER) is None
