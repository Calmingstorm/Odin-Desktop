"""Final iterations do not wait, including when the last or every run fails."""
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from src.tools.autonomous_loop import LoopManager


async def _run(*, failed, count):
    manager = LoopManager()
    manager._interruptible_wait = AsyncMock(return_value=False)

    @asynccontextmanager
    async def execution(info):
        yield

    async def iteration(*args):
        if failed:
            raise RuntimeError("provider unavailable")
        return "done"

    lid = manager.start_admitted_loop(
        "check", SimpleNamespace(id="conversation"), "owner", "Owner", iteration,
        before_start=lambda info: None, execution=execution, publish=AsyncMock(),
        on_settled=lambda info: None, max_iterations=count, interval_seconds=10,
    )
    loop = manager._loops[lid]
    await loop._task
    return loop, manager._interruptible_wait.await_args_list


@pytest.mark.parametrize("failed", [False, True])
async def test_final_iteration_never_sleeps(failed):
    loop, waits = await _run(failed=failed, count=1)
    assert waits == []
    assert loop.status == ("error" if failed else "completed")


async def test_error_iterations_back_off_and_do_not_skip_wait():
    loop, waits = await _run(failed=True, count=3)
    assert waits == [call(loop, 20), call(loop, 40)]
    assert loop.status == "error"
