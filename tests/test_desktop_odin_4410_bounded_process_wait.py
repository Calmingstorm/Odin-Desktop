"""Odin 4.41.0's tests/test_bounded_process_wait.py:
the cases his 4.37.0 to 4.41.0 changed or added.

The whole-turn cases run through Desktop's admitted request (desktop_adapters/step8_wait).
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.discord import response_guards as guards
from src.discord import tool_loop
from src.tools.process_manager import ProcessInfo, ProcessRegistry
from src.tools.result_validator import ToolResult
from tests.desktop_adapters.step8_wait import build, owner_fixture, run_loop
from tests.fakes import FakeMessage, text_response, tool_call_response


@pytest.fixture(autouse=True)
async def _owner(tmp_path):
    async for state in owner_fixture(tmp_path):
        yield state


@pytest.fixture(autouse=True)
def clock(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    now = [10000.0]
    fake = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
    monkeypatch.setattr(guards, "time", fake)
    monkeypatch.setattr(tool_loop, "time", fake)
    return now


def real_poll(*, data=b"tick 1\n", uptime=7, effective_shell="bash", pid=142784, **fields):
    info = ProcessInfo(
        pid, "sh -c 'echo tick'", "localhost", time.time() - uptime,
        effective_shell=effective_shell, total_output_bytes=len(data),
        retained_bytes=len(data), **fields,
    )
    return ProcessRegistry._output_page(info, data, 0, 4000, 8000, preview=True)


def ticks(n):
    return b"".join(b"tick %d\n" % i for i in range(1, n + 1))


def wait_nudges(fake):
    """The transcript accumulates, so the final call holds every injection."""
    return sum("no new output" in d.lower()
               for d in fake.developer_messages_of_call(len(fake.calls) - 1))


def test_remote_handle_header_parses_like_a_local_one():
    a = real_poll(pid=-1, uptime=7)
    b = real_poll(pid=-1, uptime=300)
    assert guards.wait_iteration_fingerprint("manage_process", {}, a) == "wait:mp:-1:running::7"
    assert guards.wait_iteration_fingerprint("manage_process", {}, a) == (
        guards.wait_iteration_fingerprint("manage_process", {}, b)
    )
    assert guards.wait_target_alive("manage_process", a) is True
    finished = real_poll(pid=-2, status="completed", exit_code=0)
    assert guards.wait_iteration_fingerprint("manage_process", {}, finished) == (
        "wait:mp:-2:completed:0:7"
    )
    assert guards.wait_target_alive("manage_process", finished) is False


def test_remote_slow_poll_gets_the_same_bounded_permission():
    info = ProcessInfo(-3, "sleep 1", "server", 10000)  # the fixture clock's start
    text = ProcessRegistry._output_page(info, b"", 0, 4000, 8000, preview=True)
    fp = guards.wait_iteration_fingerprint(
        "manage_process", {"action": "poll", "pid": -3, "wait_seconds": 60}, text,
        elapsed_seconds=60,
    )
    assert guards.bounded_process_wait_active(fp)


def remote_results(sizes):
    return [ToolResult(output=real_poll(pid=-1, uptime=8 * (i + 1), data=ticks(n)),
                       tool_name="manage_process") for i, n in enumerate(sizes)]


def remote_quick_polls(n):
    return [tool_call_response(("manage_process", {"action": "poll", "pid": -1}))
            for _ in range(n)]


async def test_remote_frozen_output_walks_the_ladder():
    bot, fake = build(remote_quick_polls(5))
    bot.tool_executor.execute = AsyncMock(side_effect=remote_results([3] * 5))
    text, _, error, _, _ = await run_loop(bot, FakeMessage("watch the remote ticks"))
    assert error and "no observable progress" in text
    assert bot.tool_executor.execute.await_count == 4
    assert wait_nudges(fake) == 1


async def test_remote_growing_output_never_trips():
    bot, fake = build(remote_quick_polls(6) + [text_response("remote ticks done")])
    bot.tool_executor.execute = AsyncMock(side_effect=remote_results([8, 16, 24, 32, 40, 48]))
    text, _, error, _, _ = await run_loop(bot, FakeMessage("watch the remote ticks"))
    assert text == "remote ticks done" and not error
    assert wait_nudges(fake) == 0
