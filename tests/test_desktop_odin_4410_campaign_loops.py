"""Odin 4.41.0's tests/test_campaign_loops.py: the cases his 4.37.0 to 4.41.0 changed or added.

Desktop starts a loop only with its admission, execution and publication hooks.
"""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from src.tools.autonomous_loop import LoopManager


@pytest.mark.parametrize("goal,shown", [
    ("a" * 80, "a" * 80),
    ("a" * 81, "a" * 80 + "…"),
    ("word " * 15 + "unfinished", ("word " * 15).rstrip() + "…"),
])
async def test_list_loops_marks_only_clipped_goals(goal, shown):
    manager = LoopManager()

    async def iteration(*args):
        return "done"

    @asynccontextmanager
    async def execution(info):
        yield

    async def publish(info, text):
        pass

    lid = manager.start_admitted_loop(
        goal, SimpleNamespace(id="conversation"), "owner", "Owner", iteration,
        before_start=lambda info: None, execution=execution, publish=publish,
        on_settled=lambda info: None, max_iterations=1)
    listing = manager.list_loops()
    await manager._loops[lid]._task
    assert f"**{shown}**" in listing
    assert manager._loops[lid].goal == goal
