"""Odin 4.41.0's tests/test_scheduler.py: the cases his 4.37.0 to 4.41.0 changed or added."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

from src.scheduler.scheduler import Scheduler


def _make_scheduler(tmp_path: Path) -> Scheduler:
    return Scheduler(str(tmp_path / "schedules.json"))


class TestSchedulerRetry:
    """Test retry with exponential backoff and failure tracking."""

    async def test_every_new_run_has_its_own_retries(self, tmp_path):
        """#885: after one run used all its retries, later runs got none."""
        s = _make_scheduler(tmp_path)
        s._callback = AsyncMock(side_effect=RuntimeError("host unreachable"))
        alerts = []

        async def alert(_schedule, failures):
            alerts.append(failures)

        s._failure_callback = alert
        sched = await s.add(
            "nightly", "reminder", "chan1",
            cron="0 3 * * *", max_retries=2, retry_backoff_seconds=60,
        )

        async def due(field):
            async with s._lock:
                s._schedules[0][field] = (
                    datetime.now(UTC) - timedelta(seconds=1)
                ).isoformat()
            await s._tick()
            state = s.list_all()[0]
            return state["retry_count"], "retry_at" in state

        for _night in range(3):
            assert await due("next_run") == (1, True)
            assert await due("retry_at") == (2, True)
            assert await due("retry_at") == (2, False)
        # The failures still add up over the nights, and so do the alerts.
        assert s.list_all()[0]["consecutive_failures"] == 9 and alerts == [3, 6, 9]
        attempts = [run["retry_attempt"] for run in await s.history.query(sched["id"])]
        assert sorted(attempts) == [1, 1, 1, 2, 2, 2, 3, 3, 3]

        # A run started by hand has them too.
        assert (await s.run_now(sched["id"]))["status"] == "failure"
        assert s.list_all()[0]["retry_count"] == 1 and s.list_all()[0]["retry_at"]

    async def test_a_triggered_run_has_its_own_retries(self, tmp_path):
        s = _make_scheduler(tmp_path)
        s._callback = AsyncMock(side_effect=RuntimeError("host unreachable"))
        await s.add(
            "on push", "reminder", "chan1", trigger={"source": "github", "event": "push"},
            max_retries=1, retry_backoff_seconds=60,
        )
        for _push in range(2):
            assert await s.fire_triggers("github", {"event": "push"}) == 1
            assert s.list_all()[0]["retry_count"] == 1 and s.list_all()[0]["retry_at"]
            async with s._lock:
                s._schedules[0]["retry_at"] = (
                    datetime.now(UTC) - timedelta(seconds=1)
                ).isoformat()
            await s._tick()
            assert "retry_at" not in s.list_all()[0]


class TestSchedulerResetFailures:
    async def test_reset_does_not_replay_spent_one_time_slot(self, tmp_path):
        s = _make_scheduler(tmp_path)
        cb = AsyncMock(side_effect=[RuntimeError("failed"), None])
        s._callback = cb
        sched = await s.add(
            "once", "reminder", "chan1", max_retries=2, retry_backoff_seconds=3600,
            run_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        )
        await s._tick()
        assert s.list_all()[0]["retry_at"]
        reset = await s.reset_failures(sched["id"])
        assert reset["retry_count"] == reset["consecutive_failures"] == 0
        assert "retry_at" not in reset

        reloaded = _make_scheduler(tmp_path)
        reloaded._callback = cb
        await reloaded._tick()
        cb.assert_awaited_once()
        assert "next_run" not in reloaded.list_all()[0]
        assert (await reloaded.run_now(sched["id"]))["status"] == "success"
        assert cb.await_count == 2

    async def test_reset_preserves_future_slot_after_early_manual_failure(self, tmp_path):
        s = _make_scheduler(tmp_path)
        s._callback = AsyncMock(side_effect=RuntimeError("failed"))
        sched = await s.add(
            "later", "reminder", "chan1", max_retries=2,
            run_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        )
        await s.run_now(sched["id"])
        assert s.list_all()[0]["retry_at"]
        reset = await s.reset_failures(sched["id"])
        assert "retry_at" not in reset
        assert reset["next_run"] == sched["next_run"]


class TestSchedulerPause:
    """Test that paused schedules are skipped by _tick and fire_triggers."""

    async def test_expired_paused_slot_after_prior_run_stays_inert(self, tmp_path, monkeypatch):
        s = _make_scheduler(tmp_path)
        cb = AsyncMock()
        s._callback = cb
        sched = await s.add("converted", "reminder", "chan1", cron="0 9 * * *")
        await s.run_now(sched["id"])
        last_run = s.list_all()[0]["last_run"]
        now = datetime.now(UTC)
        slot = (now + timedelta(hours=1)).isoformat()
        await s.update(sched["id"], run_at=slot, paused=True)

        class Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return (now + timedelta(hours=2)).astimezone(tz)

        monkeypatch.setattr("src.scheduler.scheduler.datetime", Later)
        resumed = await s.update(sched["id"], paused=False)
        await s._tick()
        cb.assert_awaited_once()
        assert resumed["last_run"] == last_run
        assert resumed["paused"] is True
        assert "passed while it was paused" in resumed["inert_reason"]
        assert _make_scheduler(tmp_path).list_all()[0]["inert_reason"] == resumed["inert_reason"]
        rearmed = await s.update(sched["id"], run_at=(now + timedelta(hours=3)).isoformat())
        assert not rearmed["paused"] and "inert_reason" not in rearmed

    async def test_resuming_failed_one_time_slot_respects_future_retry(self, tmp_path):
        s = _make_scheduler(tmp_path)
        s._callback = AsyncMock(side_effect=RuntimeError("failed"))
        sched = await s.add(
            "retry", "reminder", "chan1", max_retries=1, retry_backoff_seconds=3600,
            run_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        )
        await s._tick()
        paused = await s.update(sched["id"], paused=True)
        resumed = await s.update(sched["id"], paused=False)
        assert resumed["retry_at"] == paused["retry_at"]
        assert not resumed["paused"] and "inert_reason" not in resumed
        await s._tick()
        s._callback.assert_awaited_once()
