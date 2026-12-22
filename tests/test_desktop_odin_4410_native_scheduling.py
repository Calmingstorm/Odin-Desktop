"""Odin 4.41.0's tests/test_native_scheduling.py:
the cases his 4.37.0 to 4.41.0 changed or added.

Desktop saves a schedule through its owner's schedule service, into one of the owner's
conversations. It holds an overdue check for a manual run, so only a reminder runs once late.
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import pytest

from tests.desktop_adapters.carry_4410 import schedule_tools
from tests.test_desktop_schedule_recovery import graph  # noqa: F401 - fixture


def _message():
    return SimpleNamespace(channel=SimpleNamespace(id=42), author=SimpleNamespace(id=7))


class TestRepliesSayWhenItRuns:
    """#887: a new or changed schedule is confirmed on its own clock."""

    @pytest.fixture
    def real(self, graph):  # noqa: F811 - the imported fixture
        return schedule_tools(graph)

    async def _add(self, tools, **timing):
        reply = await tools._handle_schedule_task(
            _message(), {"description": "standup", "action": "reminder", "message": "m", **timing})
        return reply, tools.scheduler.list_all()[0]

    async def test_recurring(self, real):
        reply, stored = await self._add(
            real, cron="0 9 * * *", cron_timezone="America/New_York")
        assert re.fullmatch(
            rf"Scheduled recurring task \(ID: {stored['id']}\): standup\. "
            rf"Next run: {re.escape(stored['next_run'])} "
            r"\(\d{4}-\d\d-\d\d 09:00 E[SD]T\), cron in America/New_York", reply)
        # The schedule keeps its timezone when only the cron changes, and says so.
        reply = await real._handle_update_schedule(
            {"schedule_id": stored["id"], "cron": "0 15 * * *"})
        assert re.fullmatch(
            rf"Updated schedule {stored['id']}\. Next run: \S+ "
            r"\(\d{4}-\d\d-\d\d 15:00 E[SD]T\), cron in America/New_York", reply)
        listed = real._handle_list_schedules()
        assert reply.split("Next run: ")[1].split(", cron")[0] in listed

    async def test_recurring_without_a_timezone_is_utc(self, real):
        reply, stored = await self._add(real, cron="0 9 * * *")
        assert reply.endswith(f"Next run: {stored['next_run']}, cron in UTC")

    async def test_one_time_trigger_and_paused(self, real):
        reply, stored = await self._add(real, run_at="2099-01-01T09:00:00-05:00")
        assert reply.startswith("Scheduled one-time task")
        assert reply.endswith(f"standup. Next run: {stored['next_run']}")
        update = {"schedule_id": stored["id"]}
        assert (await real._handle_update_schedule({**update, "description": "d"})) == (
            f"Updated schedule {stored['id']}. Next run: {stored['next_run']}")
        assert (await real._handle_update_schedule({**update, "paused": True})) == (
            f"Updated schedule {stored['id']}. It is paused and does not run until it is resumed.")
        trigger = {"source": "github", "event": "push"}
        assert (await real._handle_update_schedule(
            {**update, "paused": False, "trigger": trigger})) == (
            f"Updated schedule {stored['id']}. Trigger: source=github, event=push")

    async def test_a_spent_one_time_schedule_has_no_next_run(self, real):
        _reply, stored = await self._add(real, run_at="2099-01-01T09:00:00-05:00")
        async with real.scheduler._lock:
            real.scheduler._schedules[0].pop("next_run")
        assert (await real._handle_update_schedule(
            {"schedule_id": stored["id"], "description": "d"})) == (
            f"Updated schedule {stored['id']}. It has no next run.")

    @pytest.mark.parametrize("retry", [False, True], ids=["initial-run", "retry"])
    async def test_running_once_is_not_next(self, real, monkeypatch, retry):
        scheduler = real.scheduler
        run_at = "2000-01-01T00:00:00+00:00"
        retry_at = "2000-01-01T00:01:00+00:00"
        entered = asyncio.Event()
        release = asyncio.Event()

        async def callback(schedule):
            if retry and not schedule.get("retry_at"):
                raise RuntimeError("first attempt failed")
            entered.set()
            await release.wait()

        scheduler._callback = callback
        owner = real.request_provider()
        stored = await scheduler.add(
            "one-time task", "reminder", owner.conversation_id, requester_id=owner.owner_id,
            run_at=run_at, max_retries=int(retry), message="m")
        if retry:
            monkeypatch.setattr(scheduler, "_compute_retry_at", lambda _: retry_at)
            await scheduler._tick()

        tick = asyncio.create_task(scheduler._tick())
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            current, = scheduler.list_all()
            assert current["next_run"] == run_at
            assert current.get("retry_at") == (retry_at if retry else None)
            reply = await real._handle_update_schedule(
                {"schedule_id": stored["id"], "description": "renamed while running"}
            )
            assert scheduler.list_all()[0]["description"] == "renamed while running"
        finally:
            release.set()
            await tick

        assert scheduler.list_all() == []
        assert reply == f"Updated schedule {stored['id']}. Its one-time run is in progress."

    @pytest.mark.parametrize("timing, suffix", [
        ({"cron": "*/5 * * * *", "cron_timezone": "America/New_York"}, "Cron in America/New_York."),
        ({"trigger": {"source": "github", "event": "push"}}, "Trigger: source=github, event=push"),
    ])
    async def test_an_active_retry_is_not_announced_as_the_next_run(self, real, timing, suffix):
        _reply, stored = await self._add(real, **timing)
        entered, release = asyncio.Event(), asyncio.Event()

        async def callback(_schedule):
            entered.set()
            await release.wait()

        real.scheduler._callback = callback
        real.scheduler._schedules[0]["retry_at"] = "2000-01-01T00:01:00+00:00"
        tick = asyncio.create_task(real.scheduler._tick())
        try:
            await asyncio.wait_for(entered.wait(), timeout=2)
            reply = await real._handle_update_schedule(
                {"schedule_id": stored["id"], "description": "renamed while retrying"})
            assert reply.endswith(f"A run is in progress. {suffix}")
            assert "Next run" not in reply
        finally:
            release.set()
            await tick

    @pytest.mark.parametrize("timing, reply", [
        ({"cron": "0 9 * * *", "cron_timezone": "America/New_York"},
         r"Next run: 2099-01-01T12:00:00\+00:00 \(2099-01-01 07:00 EST\), a retry of its failed "
         r"run\. Regular slot: 2099-01-01T14:00:00\+00:00 \(2099-01-01 09:00 EST\), "
         r"cron in America/New_York"),
        ({"run_at": "2098-12-31T09:00:00-05:00"},
         r"Next run: 2099-01-01T12:00:00\+00:00, a retry of its failed run\."),
        ({"trigger": {"source": "github", "event": "push"}},
         r"Next run: 2099-01-01T12:00:00\+00:00, a retry of its failed run\. "
         r"Trigger: source=github, event=push"),
    ], ids=["cron", "one-time", "trigger"])
    async def test_a_waiting_retry_comes_first(self, real, timing, reply):
        _reply, stored = await self._add(real, **timing)
        async with real.scheduler._lock:
            real.scheduler._schedules[0]["retry_at"] = "2099-01-01T12:00:00.123456+00:00"
            if "cron" in timing:
                real.scheduler._schedules[0]["next_run"] = "2099-01-01T14:00:00+00:00"
        update = {"schedule_id": stored["id"], "description": "d"}
        said = await real._handle_update_schedule(update)
        assert re.fullmatch(rf"Updated schedule {stored['id']}\. {reply}", said), said
        said = await real._handle_update_schedule({**update, "paused": True})
        assert said.endswith("It is paused and does not run until it is resumed.")

    @pytest.mark.parametrize("slot", ["14:05:00", "14:10:10", "14:10:10.000001", "invalid"])
    async def test_regular_slot_at_or_before_retry_is_held(self, real, slot):
        _reply, stored = await self._add(
            real, cron="*/5 * * * *", cron_timezone="America/New_York")
        async with real.scheduler._lock:
            real.scheduler._schedules[0].update(
                retry_at="2026-12-22T14:10:10.000001+00:00",
                next_run=f"2026-12-22T{slot}+00:00",
            )
        said = await real._handle_update_schedule({"schedule_id": stored["id"], "description": "d"})
        assert said == (
            f"Updated schedule {stored['id']}. Next run: 2026-12-22T14:10:10+00:00 "
            "(2026-12-22 09:10:10 EST), a retry of its failed run. "
            "Regular runs wait for the retry, cron in America/New_York."
        )
