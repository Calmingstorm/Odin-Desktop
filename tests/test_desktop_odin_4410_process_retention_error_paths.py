"""Odin 4.41.0's tests/test_process_retention_error_paths.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import base64
import json
import time
from unittest.mock import AsyncMock

import pytest

from src.tools import process_manager as pm
from tests.test_remote_processes import _Lease, _remote_info


@pytest.fixture(autouse=True)
def no_background(monkeypatch):
    monkeypatch.setattr("src.async_utils.fire_and_forget", lambda coro, **kw: coro.close())


def _exited_reply(finished_at, **exit_fields):
    return AsyncMock(return_value=(0, json.dumps({
        "ok": True, "output": base64.b64encode(b"done\n").decode(), "size": 5,
        "cursor": 5, "emitted": 5, "start": 0, "status": "exited",
        "exit": {"exit_code": 0, "finished_at": finished_at, "empty": True,
                 "containment": "owned_descendants", **exit_fields},
    })))


@pytest.mark.parametrize("skew", [0, 30, -30])
async def test_remote_runtime_is_the_supervisor_measured_duration(skew):
    """#856: start is the controller's clock after the ready reply, finish is the
    remote wall clock; the settled runtime comes from the supervisor's own
    monotonic measurement instead of mixing the two."""
    reg = pm.ProcessRegistry(remote_exec=_exited_reply(time.time() + skew, duration=10.0))
    info = _remote_info(_Lease())
    info.start_time = time.time() - 12  # ready reply arrived 2 s after the remote start
    reg._processes[info.pid] = info
    header = (await reg.poll(info.pid)).split("\n", 1)[0]
    assert info.runtime_s == 10.0
    assert pm.runtime_seconds(info, now=time.time() + 3600) == 10.0
    assert " uptime=10s " in header
    assert reg.list_all().splitlines()[2].split()[3] == "10s"
    reg._expire_output(info)


async def test_restore_fallback_never_stands_in_for_the_measured_exit():
    reg = pm.ProcessRegistry(remote_exec=_exited_reply(time.time(), duration=120.0))
    info = _remote_info(_Lease())
    info.start_time = time.time() - 125
    info.finished_at = info.start_time  # what a restored, unfinished manifest gets
    reg._processes[info.pid] = info
    await reg.poll(info.pid)
    assert pm.runtime_seconds(info) == 120.0
    reg._expire_output(info)


@pytest.mark.parametrize("duration", [None, True, -1, float("nan"), "10"])
async def test_missing_or_invalid_duration_falls_back_to_wall_clocks(duration):
    fields = {} if duration is None else {"duration": duration}
    finished = time.time()
    reg = pm.ProcessRegistry(remote_exec=_exited_reply(finished, **fields))
    info = _remote_info(_Lease())
    info.start_time = finished - 7
    reg._processes[info.pid] = info
    await reg.poll(info.pid)
    assert info.runtime_s is None
    assert pm.runtime_seconds(info) == pytest.approx(7, abs=0.01)
    reg._expire_output(info)
