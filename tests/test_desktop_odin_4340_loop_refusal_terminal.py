"""Odin 4.32.0 (PR #823, #800) on Desktop: a refused loop goal ends at its first refusal.

Odin's tests/test_loop_refusal_terminal.py, case for case. Desktop's start_loop stays closed until
durable admission (tests/test_desktop_final_history.py pins it), so the loop's coroutine state is
seeded by seed_neutral_callback_task, as in the frozen loop cases, and the cases run on the real
loop body: no resubmission, no completion announcement, and a transport error without a retry
time is handled, not crashed.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace as N
from unittest.mock import AsyncMock

import pytest

from src.error_presentation import LLM_REFUSED_TEXT
from src.llm.errors import LLMRequestError, LLMTransportError
from src.tools.autonomous_loop import (
    DEFAULT_INTERVAL_SECONDS,
    LoopIterationResult,
    LoopManager,
)
from tests.desktop_adapters.final_history import seed_neutral_callback_task


async def _run(callback, max_iterations):
    manager = LoopManager()
    channel = N(id=1, send=AsyncMock())
    manager._interruptible_wait = AsyncMock(return_value=False)
    loop_id = seed_neutral_callback_task(
        manager, goal="goal", channel=channel, requester_id="1", requester_name="test",
        iteration_callback=callback, stop_condition="done", max_iterations=max_iterations,
        interval_seconds=DEFAULT_INTERVAL_SECONDS,  # start_loop's default
    )
    info = manager._loops[loop_id]
    await info._task
    posts = [c.args[0] for c in channel.send.await_args_list]
    return info, posts, callback


@pytest.mark.parametrize("max_iterations", [1, 5])
async def test_a_refused_iteration_result_ends_the_loop(max_iterations):
    callback = AsyncMock(return_value=LoopIterationResult(
        LLM_REFUSED_TEXT, is_error=True, failure_class="refused"))
    info, posts, cb = await _run(callback, max_iterations)
    assert cb.await_count == 1
    assert info.status == "error"
    assert any(p.endswith(LLM_REFUSED_TEXT) and "stopped" in p for p in posts)
    assert not any("completed after" in p for p in posts)


async def test_a_refusal_raised_by_the_callback_ends_the_loop():
    callback = AsyncMock(side_effect=LLMRequestError("no", code="cyber_policy"))
    info, posts, cb = await _run(callback, 5)
    assert cb.await_count == 1
    assert info.status == "error"
    assert any(LLM_REFUSED_TEXT in p for p in posts)


async def test_the_notice_of_a_refusal_goes_where_the_loop_posts():
    """The conversation that started the loop has ended its turn: posting there is refused."""
    @asynccontextmanager
    async def execution(info):
        yield

    posts, ended = [], []

    async def publish(info, text):
        posts.append((info.status, text))

    manager = LoopManager()
    started_in = N(id=1, send=AsyncMock(side_effect=PermissionError("the turn has ended")))
    loop_id = manager.start_admitted_loop(
        "goal", started_in, "1", "test",
        AsyncMock(side_effect=LLMRequestError("no", code="content_filter")),
        before_start=lambda info: None, execution=execution, publish=publish,
        on_settled=lambda info: ended.append(info.status), max_iterations=5)
    await manager._loops[loop_id]._task
    assert [status for status, _ in posts] == ["error"] == ended
    assert posts[0][1].startswith(f"Loop `{loop_id}` stopped: ")


async def test_a_transport_error_without_retry_time_is_handled_not_crashed():
    callback = AsyncMock(side_effect=[LLMTransportError("network"), "all good"])
    info, posts, cb = await _run(callback, 2)
    assert cb.await_count == 2
    assert any("ERROR" in h for h in info._iteration_history)
    assert info.status == "completed"
