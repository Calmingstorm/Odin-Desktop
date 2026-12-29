"""What a loop says at its end (#925), and what a silent loop keeps to itself (#869)."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.llm.errors import LLMTransportError
from src.llm.types import LLMResponse, ToolCall
from src.tools.autonomous_loop import LoopIterationResult, LoopManager
from tests.test_desktop_background_core import cleanup, notified, session
from tests.test_desktop_core_lifecycle import request
from tests.test_desktop_request_core import settled
from tests.test_desktop_silent_loop_core import LOOP, LoopProvider

FAILED = LoopIterationResult("The backup host did not answer.", is_error=True)


async def _run(results, *, mode="notify", runs=None):
    """Run a loop to its end without its waits; returns it and what it posted.

    Desktop publishes through the admitted loop's callback, not channel.send.
    """
    manager = LoopManager()
    manager._interruptible_wait = AsyncMock(return_value=False)
    publish = AsyncMock()
    loop_id = manager.start_admitted_loop(
        "check the backup", SimpleNamespace(id=1), "1", "sam", AsyncMock(side_effect=results),
        before_start=lambda info: None, execution=lambda info: nullcontext(),
        publish=publish, on_settled=lambda info: None,
        mode=mode, stop_condition="done", max_iterations=runs or len(results))
    loop = manager._loops[loop_id]
    await loop._task
    posts = [call.args[1].replace(loop_id, "ID") for call in publish.await_args_list]
    assert loop.end_notice.replace(loop_id, "ID") == posts[-1]
    return loop, posts


async def test_a_loop_whose_runs_all_worked_ends_as_before():
    loop, posts = await _run(["one", "two", "three"])
    assert loop.status == "completed"
    assert posts == ["one", "two", "three", "Loop `ID` completed after 3 iterations."]


@pytest.mark.parametrize("runs,notice", [
    (1, "Loop `ID` ended: its only iteration failed. Error: The backup host did not answer."),
    (3, "Loop `ID` ended after 3 iterations and all of them failed. "
        "Error: The backup host did not answer."),
    (4, "Loop `ID` ended after 4 iterations and all of them failed. "
        "Error: The backup host did not answer."),
])
async def test_a_short_loop_whose_runs_all_failed_is_not_completed(runs, notice):
    loop, posts = await _run([FAILED] * runs)
    assert loop.status == "error"
    assert posts == [notice]


async def test_five_failures_in_a_row_still_stop_a_loop_early():
    loop, posts = await _run([FAILED] * 8)
    assert (loop.status, loop.iteration_count) == ("error", 5)
    assert posts == ["Loop `ID` stopped after 5 consecutive errors. "
                     "Last error: The backup host did not answer."]


async def test_a_loop_that_failed_only_at_its_end_says_so():
    loop, posts = await _run(["fine", FAILED])
    assert loop.status == "completed"  # some of its runs did work
    assert posts == ["fine", "Loop `ID` ended after 2 iterations and the last one failed. "
                             "Error: The backup host did not answer."]


DRAFT = "No change. Internal notes: sample draft."


async def _run_core(tmp_path, responses, mode):
    """Start through IPC and compare the chat, notification, Work and durable requests."""
    provider = LoopProvider({"goal": f"{LOOP} check the backup", "mode": mode,
                             "max_iterations": len(responses)}, responses)
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider)
    try:
        core.config.tools.max_tool_iterations_loop = 1
        manager = core.engine.deps.loop_manager
        manager._interruptible_wait = AsyncMock(return_value=False)
        sent = await request(reader, writer, "submission.send", {
            "client_submission_id": "loop", "conversation_id": cid, "text": "Start the loop"})
        assert sent["ok"], sent
        await settled(core)
        loop, = manager._loops.values()
        await asyncio.wait_for(loop._task, 5)
        row, = (await request(reader, writer, "work.list", {"kind": "loop"}))["result"]["items"]
        assert row["state"] == loop.status
        assert row["settlement"]["state"] == "settled" and not row["actions"]
        assert row["detail"]["iteration_count"] == len(responses)
        assert row["detail"]["end_notice"] == loop.end_notice
        assert DRAFT not in str(row)
        assert notified(core, "loop") == [loop.end_notice]
        rid = row["request_id"]
        outcome = "failed" if loop.status == "error" else "completed"
        assert core.requests.get_request(rid)["state"] == outcome
        states = [r[0] for r in core.store.connection.execute(
            "SELECT r.state FROM desktop_requests r JOIN desktop_background_requests b "
            "ON b.request_id=r.request_id WHERE b.kind='loop_iteration' ORDER BY r.rowid")]
        posts = [m["text"].replace(loop.id, "ID") for m in core.transcript.list(cid)["items"]
                 if m["request_id"] == rid]
        return loop, posts, states
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.parametrize("runs,start", [
    (1, "Loop `ID` ended: its only iteration failed. Error: "),
    (5, "Loop `ID` stopped after 5 consecutive errors. Last error: "),
])
@pytest.mark.parametrize("mode", ["silent", "notify"])
@pytest.mark.parametrize("answer,reason", [
    (LLMResponse(text=DRAFT, stop_reason="incomplete"),
     "This response was cut off before it finished."),
    (LLMResponse(text=DRAFT, stop_reason="tool_use",
                 tool_calls=[ToolCall("probe", "parse_time", {"expression": "now"})]),
     "Iteration hit the loop tool-iteration cap (1) after 1 tool calls without a final summary."),
], ids=["cut off", "too many tools"])
async def test_an_unfinished_answer_is_kept_but_only_its_failure_is_posted(
    tmp_path, answer, reason, mode, runs, start
):
    loop, posts, states = await _run_core(tmp_path, [answer] * runs, mode)
    assert loop.status == "error"
    assert states == ["failed"] * runs
    assert len(posts) == 1 and posts[0].startswith(start + reason)
    assert DRAFT not in posts[0]
    assert DRAFT in loop._iteration_history[-1]
    assert posts[0].removeprefix(start) in loop._iteration_history[-1]


@pytest.mark.parametrize("mixed", [False, True])
async def test_four_runs_end_with_matching_chat_and_work_status(tmp_path, mixed):
    failed = LLMResponse(text=DRAFT, stop_reason="incomplete")
    replies = [LLMResponse(text="fine") if mixed else failed, failed, failed, failed]
    loop, posts, states = await _run_core(tmp_path, replies, "silent")
    assert loop.status == ("completed" if mixed else "error")
    assert states == ["completed" if mixed else "failed", "failed", "failed", "failed"]
    which = "the last one" if mixed else "all of them"
    assert posts == [f"Loop `ID` ended after 4 iterations and {which} failed. "
                     "Error: This response was cut off before it finished."]


async def test_silent_slowdown_adds_no_chat_post(tmp_path):
    loop, posts, states = await _run_core(tmp_path, [LLMResponse(text="same")] * 4, "silent")
    assert states == ["completed"] * 4
    assert loop.interval_seconds == 120
    assert posts == ["Loop `ID` completed after 4 iterations."]


@pytest.mark.parametrize("body", ["print('kept exactly')", "x" * 4000 + "\nrest of code"])
async def test_desktop_keeps_code_blocks_verbatim_without_discord_cut(body):
    """Admitted equivalents of test_loop_error_sanitization's two delivery cases."""
    response = f"```python\n{body}\n```"
    _, posts = await _run([response])
    assert posts == [response, "Loop `ID` completed after 1 iterations."]


async def test_a_failure_that_a_later_run_made_good_is_not_an_ending():
    loop, posts = await _run([FAILED, FAILED, "fine"])
    assert loop.status == "completed"
    assert posts == ["fine", "Loop `ID` completed after 3 iterations."]


async def test_the_reason_is_the_readable_text_never_the_providers_page():
    page = "<html><body>502 Bad Gateway from 10.0.0.7</body></html>"
    loop, posts = await _run([LLMTransportError(page)])
    assert loop.status == "error"
    assert len(posts) == 1 and posts[0].startswith("Loop `ID` ended: its only iteration failed.")
    assert "<html>" not in posts[0] and "10.0.0.7" not in posts[0]


@pytest.mark.parametrize("mode,said", [
    ("silent", []),
    ("notify", ["same", "same", "same",
                "Loop `ID`: 3 identical outputs detected — increasing interval from "
                "60s to 120s.", "same"]),
])
async def test_a_silent_loop_slows_down_without_a_notice_and_still_says_it_ended(mode, said):
    loop, posts = await _run(["same"] * 4, mode=mode)
    assert loop.interval_seconds == 120  # it does slow down
    assert posts == [*said, "Loop `ID` completed after 4 iterations."]


async def test_a_silent_loop_still_reports_what_it_marks_and_how_it_failed():
    loop, posts = await _run(["all quiet", "[ALERT] disk full", FAILED], mode="silent")
    assert loop.status == "completed"
    assert posts == ["[ALERT] disk full",
                     "Loop `ID` ended after 3 iterations and the last one failed. "
                     "Error: The backup host did not answer."]
