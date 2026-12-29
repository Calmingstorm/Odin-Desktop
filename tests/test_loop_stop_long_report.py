"""#816: Desktop keeps the complete report and passes the stop marker to the manager."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

from src.discord.tool_loop import ToolLoopRunner
from src.tools.autonomous_loop import LOOP_STOP_SENTINEL, LoopManager


async def _run_loop(text: str):
    runner = object.__new__(ToolLoopRunner)
    runner._turn_recorder = N(_maybe_loop_reflect=lambda **kw: None)
    manager = LoopManager()
    channel = N(id=1, send=AsyncMock())
    manager._interruptible_wait = AsyncMock(return_value=False)

    async def iteration(*args):
        return await runner._finalize_loop(N(
            final_text=text,
            completed_naturally=True, _trajectory=None, _loop_details=[],
            _loop_id="test", prompt="check", user_id="1",
        ))

    loop_id = manager.start_admitted_loop(
        "check", channel, "1", "test", iteration, stop_condition="done", max_iterations=3,
        before_start=lambda _: None, execution=lambda _: nullcontext(),
        publish=lambda _, text: channel.send(text), on_settled=lambda _: None,
    )
    info = manager._loops[loop_id]
    await info._task
    assert (info.iteration_count, manager._interruptible_wait.await_count) == (1, 0)
    return [c.args[0] for c in channel.send.await_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("report_chars", [1_800, 2_100, 6_000])
async def test_loop_stops_after_one_iteration_whatever_the_report_length(report_chars):
    posts = await _run_loop("a" * report_chars + "\n" + LOOP_STOP_SENTINEL)
    assert any("a" * report_chars in p for p in posts)


@pytest.mark.asyncio
async def test_a_long_report_reaches_the_manager_intact():
    runner = object.__new__(ToolLoopRunner)
    runner._turn_recorder = N(_maybe_loop_reflect=lambda **kw: None)
    st = N(final_text="b" * 6_000 + "\n" + LOOP_STOP_SENTINEL, completed_naturally=True,
           _trajectory=None, _loop_details=[], _loop_id="t", prompt="p", user_id="1")
    text = await runner._finalize_loop(st)
    assert text == st.final_text


@pytest.mark.asyncio
async def test_loop_cap_notice_points_to_settings_without_the_partial_result():
    runner = object.__new__(ToolLoopRunner)
    runner._turn_recorder = N(_maybe_loop_reflect=lambda **kw: None)
    st = N(final_text="partial", completed_naturally=False, _trajectory=None, _loop_details=[],
           _loop_id="t", prompt="p", user_id="1", loop_cap=4, tool_calls_made=5)
    text = await runner._finalize_loop(st)
    assert "partial" in text and "partial" not in text.reason
    assert "tools.max_tool_iterations_loop` in settings" in text.reason


@pytest.mark.asyncio
async def test_a_marker_in_a_long_report_is_not_posted():
    text = "a" * 1945 + "\n" + LOOP_STOP_SENTINEL + "\n" + "b" * 100
    posts = await _run_loop(text)
    assert posts and not any("LOOP" in p for p in posts)
