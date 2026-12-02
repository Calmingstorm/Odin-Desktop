"""Quiet process permission is bounded waiting, never manufactured progress.

Wait fingerprints also read the poll header the process manager really writes.
"""
import json
import time
from types import SimpleNamespace

import pytest

from src.discord import response_guards as guards
from src.discord import tool_loop
from src.tools.process_manager import ProcessInfo, ProcessRegistry
from src.tools.result_validator import ToolResult
from tests.fakes import tool_call_response


def report(**changes):
    meta = dict(kind="process_output", pid=77, generation="a" * 32,
                status="running", exit_code=None, lifetime_deadline=13600)
    meta.update(changes)
    return ("[PID 77] status=running uptime=1s output_bytes=0\n(no output yet)"
            "\n[output retention] " + json.dumps(meta))


def fingerprint(text=None, elapsed=60, **args):
    return guards.wait_iteration_fingerprint(
        "manage_process", dict(action="poll", pid=77, wait_seconds=60, **args),
        report() if text is None else text, elapsed_seconds=elapsed,
    )


@pytest.fixture(autouse=True)
def clock(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    now = [10000.0]
    fake = SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0])
    monkeypatch.setattr(guards, "time", fake)
    monkeypatch.setattr(tool_loop, "time", fake)
    return now


# The header the process manager really writes (2026-11-17 battery). Every local
# start sets effective_shell (since v4.12.0), which the header puts between the
# status and output_bytes. A fixed field order lost the byte count, so every
# running poll fingerprinted alike and a job printing a line a second walked the
# frozen-wait ladder. These render through _output_page, never a typed header.


def real_poll(*, data=b"tick 1\n", uptime=7, effective_shell="bash", pid=142784, **fields):
    info = ProcessInfo(
        pid, "sh -c 'echo tick'", "localhost", time.time() - uptime,
        effective_shell=effective_shell, total_output_bytes=len(data),
        retained_bytes=len(data), **fields,
    )
    return ProcessRegistry._output_page(info, data, 0, 4000, 8000, preview=True)


def ticks(n):
    return b"".join(b"tick %d\n" % i for i in range(1, n + 1))


def test_real_header_has_fields_between_status_and_bytes():
    header = real_poll().split("\n", 1)[0]
    assert header.startswith("[PID 142784] status=running effective_shell=bash uptime=")
    assert header.endswith(" output_bytes=7")


def test_real_header_output_growth_is_progress():
    a = guards.wait_iteration_fingerprint("manage_process", {}, real_poll(data=ticks(1)))
    b = guards.wait_iteration_fingerprint(
        "manage_process", {}, real_poll(data=ticks(2), uptime=8),
    )
    assert a == "wait:mp:142784:running::7"
    assert b == "wait:mp:142784:running::14"


def test_real_header_frozen_output_still_matches():
    """Uptime alone is still not progress: a silent job keeps tripping."""
    a = guards.wait_iteration_fingerprint("manage_process", {}, real_poll(uptime=7))
    b = guards.wait_iteration_fingerprint("manage_process", {}, real_poll(uptime=300))
    assert a == b


@pytest.mark.parametrize("fields", [
    {"effective_shell": None},
    {"effective_shell": "sh"},
    {"transport_unknown": True},
    {"status": "completed", "exit_code": 0},
    {"status": "failed", "exit_code": 4},
    {"status": "killed", "exit_code": -15, "termination_reason": "cancellation"},
    {"status": "killed", "exit_code": -9, "termination_reason": "timeout",
     "transport_unknown": True},
])
def test_every_rendered_header_shape(fields):
    data = ticks(2)
    text = real_poll(data=data, **fields)
    status = fields.get("status", "running")
    exit_code = fields.get("exit_code")
    expected_exit = "" if exit_code is None else exit_code
    assert guards.wait_iteration_fingerprint("manage_process", {}, text) == (
        f"wait:mp:142784:{status}:{expected_exit}:{len(data)}"
    )
    assert guards.wait_target_alive("manage_process", text) is (status == "running")


def test_bytes_come_from_the_header_line_only():
    """Output text can't stand in for the byte count, and a header that has
    none (an unknown remote outcome) stays without one."""
    text = "[PID 5] status=unknown outcome_unknown=true\nreply said output_bytes=12"
    assert guards.wait_iteration_fingerprint("manage_process", {}, text) == "wait:mp:5:unknown::"


def quick_polls(n):
    return [tool_call_response(("manage_process", {"action": "poll", "pid": 77}))
            for _ in range(n)]


def real_results(sizes):
    return [ToolResult(output=real_poll(pid=77, uptime=8 * (i + 1), data=ticks(n)),
                       tool_name="manage_process") for i, n in enumerate(sizes)]


def wait_nudges(fake):
    """The transcript accumulates, so the final call holds every injection."""
    return sum("no new output" in d.lower()
               for d in fake.developer_messages_of_call(len(fake.calls) - 1))


