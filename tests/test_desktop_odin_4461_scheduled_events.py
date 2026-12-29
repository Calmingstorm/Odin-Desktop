"""Scheduled dispatch uses Desktop's admitted conversation, not a WebUI or Discord sink."""
from unittest.mock import AsyncMock

import pytest

from src.scheduler.scheduler import NonRetryableScheduleError
from src.tools import ToolResult
from src.tools.execution_outcome import OrderEvidence, order_begins, order_evidence, order_refused
from src.tools.output_authorization import request_scope_authorizer
from tests.desktop_adapters.carry_4410 import CONVERSATION, OWNER, scheduled_events


def workflow(*steps):
    return {"id": "s", "requester_id": OWNER, "channel_id": CONVERSATION,
            "description": "status", "action": "workflow", "steps": list(steps)}


@pytest.mark.parametrize("order_tool", ["generate_audio", "audio_library"])
@pytest.mark.parametrize("refused_first", [True, False])
async def test_refusal_never_leaves_a_different_step_unguarded(order_tool, refused_first):
    # Observe the guard at the dispatch boundary, not just how the run settled.
    transitions = []

    async def mark(run):
        transitions.append((run.orders, run.other_step_started))

    async def dispatch(_message, name, _values):
        if name == order_tool:
            if await order_begins():
                await order_refused()
            return ToolResult("Refused", ok=False)
        transitions.append((name, evidence.other_step_started))
        return ToolResult("sent")

    order = {"tool_name": order_tool, "on_failure": "continue"}
    if order_tool == "audio_library":
        order["tool_input"] = {"action": "save_voice"}
    other = {"tool_name": "run_command"}
    steps = [order, other] if refused_first else [other, order]
    evidence = OrderEvidence(mark_retry=mark)
    token = order_evidence.set(evidence)
    try:
        await scheduled_events(dispatch, AsyncMock())._on_scheduled_task(workflow(*steps))
    finally:
        order_evidence.reset(token)
    if refused_first:
        assert transitions == [(1, False), (0, False), (0, True), ("run_command", True)]
    else:
        assert transitions == [("run_command", True), (1, True), (0, True)]


@pytest.mark.parametrize("action", ["get_clip", "try_voice"])
async def test_posting_audio_after_a_refusal_rearms_before_dispatch(action):
    mark = AsyncMock()
    evidence = OrderEvidence(mark_retry=mark, refused=True)

    async def post(_message, name, fields):
        mark.assert_awaited_once_with(evidence)
        assert evidence.other_step_started and fields["action"] == action
        return ToolResult("posted")

    token = order_evidence.set(evidence)
    try:
        await scheduled_events(post, AsyncMock())._on_scheduled_task(workflow({
            "tool_name": "audio_library", "tool_input": {"action": action, "post": True},
        }))
    finally:
        order_evidence.reset(token)
    mark.assert_awaited_once_with(evidence)


async def test_skipped_step_does_not_rearm_but_failed_guard_prevents_dispatch():
    mark = AsyncMock(side_effect=OSError("cannot persist retry guard"))
    evidence = OrderEvidence(mark_retry=mark, refused=True)
    dispatch, publish = AsyncMock(), AsyncMock()
    events = scheduled_events(dispatch, publish)
    token = order_evidence.set(evidence)
    try:
        await events._on_scheduled_task(workflow({"tool_name": "run_command", "condition": "go"}))
        mark.assert_not_awaited()
        assert not evidence.other_step_started
        with pytest.raises(RuntimeError, match="Scheduled workflow failed"):
            await events._on_scheduled_task(workflow({"tool_name": "run_command"}))
    finally:
        order_evidence.reset(token)
    mark.assert_awaited_once_with(evidence)
    dispatch.assert_not_awaited()
    assert "cannot persist retry guard" in publish.await_args.args[1]


async def test_scheduled_tools_recheck_live_authority_between_steps():
    allowed = {"run_command"}

    async def revoke(_message, name, _values):
        allowed.remove(name)
        return ToolResult("done")

    dispatch, publish = AsyncMock(side_effect=revoke), AsyncMock()
    events = scheduled_events(dispatch, publish)
    token = request_scope_authorizer.set(lambda: allowed)
    try:
        with pytest.raises(RuntimeError, match="Scheduled workflow failed"):
            await events._on_scheduled_task(workflow(*[{"tool_name": "run_command"}] * 2))
    finally:
        request_scope_authorizer.reset(token)
    dispatch.assert_awaited_once()
    assert "Permission denied: restricted tool authority" in publish.await_args.args[1]


@pytest.mark.parametrize("action", ["check", "workflow"])
@pytest.mark.parametrize("outcome", ["ok", "failure", "unknown"])
async def test_inline_result_keeps_its_last_line_beyond_a_discord_post(action, outcome):
    output = "line\n" * 500 + "final detail"
    result = ToolResult(output, ok=outcome == "ok", uncertain_outcome=outcome == "unknown")
    publish = AsyncMock()
    events = scheduled_events(AsyncMock(return_value=result), publish)
    schedule = workflow({"tool_name": "run_command"})
    if action == "check":
        schedule.update(action=action, tool_name="run_command")
    if outcome == "ok":
        await events._on_scheduled_task(schedule)
    else:
        error = NonRetryableScheduleError if outcome == "unknown" else RuntimeError
        with pytest.raises(error):
            await events._on_scheduled_task(schedule)
    publish.assert_awaited_once()
    assert output in publish.await_args.args[1]
