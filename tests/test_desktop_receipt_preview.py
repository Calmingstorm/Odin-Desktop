"""Odin 4.35.1 carry: spawn_agent and start_loop receipts mark a cut goal.

The helper cases are Odin's (tests/test_native_agents_tasks.py at 4.35.1). The
receipt cases drive Desktop's real handlers with Desktop's durable background
admission (Odin's own handler tests need his Discord-bound path, which Desktop
excludes by design).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from src.discord.native_tools.agents_tasks import (
    RECEIPT_GOAL_PREVIEW_CHARS,
    _receipt_goal_preview,
)
from tests.test_desktop_agent_reports import _Admission
from tests.test_native_agents_tasks import _tools

LONG_GOAL = (
    "On localhost use analyze_image exactly once on /home/odin/vision-fixtures/"
    "fixture-5.png with a prompt asking for the four-digit number, then return it."
)


def _request(request_id: str = "req-1"):
    return SimpleNamespace(id=request_id, request_id=request_id, conversation_id="conv-1",
                           owner_id="owner", owner_name="owner",
                           channel=SimpleNamespace(id="conv-1"),
                           author=SimpleNamespace(id="owner", name="owner"))


def _desktop_tools():
    t = _tools()
    t._background_admission = _Admission()
    t._work_service = MagicMock()
    t._publish_background = AsyncMock()
    return t


# -- receipts through Desktop's handlers ---------------------------------------


async def test_spawn_receipt_marks_a_cut_goal_and_the_agent_gets_it_whole():
    t = _desktop_tools()
    t._agent_manager.spawn.return_value = "agent-1"
    t._agent_manager._agents = {"agent-1": MagicMock()}
    out = await t._handle_spawn_agent(_request(), {"label": "V", "goal": LONG_GOAL})
    assert out == (
        "Agent 'V' spawned (ID: `agent-1`). Working on: On localhost use analyze_image "
        "exactly once on /home/odin/vision-fixtures/fixture-5.png with a…"
    )
    assert t._agent_manager.spawn.call_args.kwargs["goal"] == LONG_GOAL


async def test_spawn_receipt_keeps_a_short_goal_whole():
    t = _desktop_tools()
    t._agent_manager.spawn.return_value = "agent-1"
    t._agent_manager._agents = {"agent-1": MagicMock()}
    out = await t._handle_spawn_agent(_request(), {"label": "worker", "goal": "do it"})
    assert out == "Agent 'worker' spawned (ID: `agent-1`). Working on: do it"


async def test_loop_receipt_marks_a_cut_goal_and_the_loop_gets_it_whole():
    phrase = "watch the deploy logs on the staging host "
    goal = phrase * 4
    t = _desktop_tools()
    t._loop_manager.start_admitted_loop.return_value = "loop123"
    out = t._handle_start_loop(_request(), {"goal": goal, "interval_seconds": 30})
    await asyncio.sleep(0)
    assert out.split("**")[1] == phrase * 2 + "watch the…"
    assert t._loop_manager.start_admitted_loop.call_args.kwargs["goal"] == goal


# -- the helper (Odin's cases) -------------------------------------------------


def test_a_goal_that_fits_is_unchanged():
    goal = "x" * RECEIPT_GOAL_PREVIEW_CHARS
    assert _receipt_goal_preview(goal) == goal
    assert _receipt_goal_preview("") == ""


def test_a_long_goal_is_cut_at_whitespace_and_marked():
    goal = "alpha " * 30
    preview = _receipt_goal_preview(goal)
    assert preview.endswith("alpha…")
    assert len(preview) <= RECEIPT_GOAL_PREVIEW_CHARS + 1
    assert goal.startswith(preview[:-1])


def test_a_long_word_is_cut_at_the_limit_and_marked():
    goal = "/tmp/" + "a" * 200
    assert _receipt_goal_preview(goal) == goal[:RECEIPT_GOAL_PREVIEW_CHARS] + "…"


def test_hard_cut_keeps_a_nonbreaking_space_at_character_100():
    goal = "x" * 99 + " MB"
    assert _receipt_goal_preview(goal) == goal[:100] + "…"


def test_whitespace_in_the_first_half_does_not_shorten_the_cut():
    goal = "run " + "b" * 200
    assert _receipt_goal_preview(goal) == goal[:RECEIPT_GOAL_PREVIEW_CHARS] + "…"


def test_a_newline_or_tab_counts_as_a_boundary():
    assert _receipt_goal_preview("c" * 70 + "\n" + "d" * 60) == "c" * 70 + "…"
    assert _receipt_goal_preview("c" * 70 + "\t" + "d" * 60) == "c" * 70 + "…"


def test_a_backtick_left_open_by_the_cut_is_still_marked():
    goal = (
        "On localhost count the files in the common license directory using "
        "`ls -1A /usr/share/common-licenses | wc -l` and report the count."
    )
    preview = _receipt_goal_preview(goal)
    assert preview.count("`") == 1
    assert preview.endswith("…")
    assert goal.startswith(preview[:-1])
