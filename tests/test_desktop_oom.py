"""Linux memory pressure without inducing a shortage or using a live session."""
import re
import sys
from pathlib import Path

import pytest

from tests.desktop_adapters import step8_runner
from tests.desktop_adapters.process_cases import temporary_owner

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux OOM selection")


@pytest.mark.parametrize("route", ["run_command", "manage_process", "signal"])
async def test_local_task(runtime_owner, tmp_path, monkeypatch, route):
    async with step8_runner._runtime(tmp_path, monkeypatch) as runtime:
        async def execute(tool, **params):
            return await runtime.executor.execute(tool, params, user_id=step8_runner.owner_id())

        host = step8_runner.HOST
        if route == "signal":
            result = await execute("run_command", host=host, command="printf before; kill -KILL $$")
            assert not result.ok and not result.uncertain_outcome and result.exit_code == -9
            assert result.output == (
                "Command failed (exit -9):\nbefore\n[command execution] signal=SIGKILL"
            )
            after = await execute("run_command", host=host, command="printf after")
            assert after.ok and after.output == "after"
            return

        score = Path("/proc/self/oom_score_adj")
        before = int(score.read_text())
        command = ('printf "scores: "; cat /proc/$PPID/oom_score_adj /proc/$$/oom_score_adj '
                   '/proc/self/oom_score_adj; printf end')
        if route == "manage_process":
            start = await execute(route, action="start", host=host, command=command)
            assert start.ok, start.output
            pid = int(re.search(r"\(PID (\d+)\)", start.output)[1])
            result = await execute(route, action="poll", pid=pid, wait_seconds=10)
            assert "exit_code=0" in result.output
        else:
            result = await execute(route, host=host, command=command)
        assert result.ok, result.output
        values = result.output.split("scores: ")[1].split("end")[0]
        owner, shell, child = map(int, values.split())
        assert owner == before == int(score.read_text())
        assert shell == child == min(before + 500, 1000)


@pytest.fixture
def runtime_owner(tmp_path):
    with temporary_owner(tmp_path / "owner") as owner:
        yield owner
