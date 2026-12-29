"""Restart the Desktop scheduler from real, isolated publications, without external effects."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

import src.scheduler.scheduler as engine
from src.desktop.schedule_recovery import recover_due
from src.scheduler.scheduler import Scheduler


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        instant = datetime(2026, 12, 30, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)

    monkeypatch.setattr(engine, "datetime", Clock)
    return Clock


@pytest.fixture
def boot(tmp_path):
    def load():
        return Scheduler(str(tmp_path / "schedules.json"), desktop_recovery=True)

    return load


@pytest.mark.parametrize("action", ["reminder", "digest", "workflow"])
@pytest.mark.parametrize("timing", [{"cron": "0 8 * * *"}, {"trigger": {"source": "github"}}])
@pytest.mark.parametrize("phase", ["reservation", "admission", "crash", "quit", "settled"])
async def test_retry_restart(clock, boot, tmp_path, timing, action, phase):
    scheduler = boot()
    payload = {"steps": [{"tool_name": "get_time"}]} if action == "workflow" else {}
    row = await scheduler.add("retry", action, "chat", max_retries=1, **payload, **timing)
    scheduler._callback = AsyncMock(side_effect=RuntimeError("retry"))
    await scheduler.run_now(row["id"])
    [failed] = scheduler.list_all()
    clock.instant = datetime.fromisoformat(failed["retry_at"])
    entered = asyncio.Event()
    saved = tmp_path / "crash.json"
    publish = scheduler._publish

    async def intercept(candidate):
        await publish(candidate)
        if phase == "reservation" and not saved.exists():
            saved.write_bytes(scheduler.data_path.read_bytes())
        if phase == "admission" and candidate[0].get("run_started_at"):
            raise asyncio.CancelledError

    async def callback(run):
        scheduler.assert_run_binding(run)
        entered.set()
        if phase in {"quit", "crash"}:
            if phase == "crash":
                saved.write_bytes(scheduler.data_path.read_bytes())
            await asyncio.Event().wait()

    scheduler._publish = intercept
    scheduler._callback = callback
    if phase in {"quit", "crash"}:
        await scheduler._tick(wait=False)
        await asyncio.wait_for(entered.wait(), 2)
        await scheduler.stop()
    else:
        await scheduler._tick()
    assert entered.is_set() == (phase != "admission")
    if phase in {"reservation", "crash"}:
        scheduler.data_path.write_bytes(saved.read_bytes())
    restarted = boot()
    [current] = restarted.list_all()
    replay = phase in {"admission", "reservation"} or (
        phase in {"quit", "crash"} and action != "workflow"
    )
    assert ("retry_at" in current) is replay
    assert not {"run_started_at", "run_binding", "_ordering_retry_at"} & current.keys()
    if phase == "admission":
        assert current == failed
    if phase in {"quit", "crash"}:
        assert current["settlement"] == "unknown"
    restarted._callback = AsyncMock()
    await restarted._tick()
    assert restarted._callback.await_count == int(replay)
    again = boot()
    [final] = again.list_all()
    assert final.get("next_run") == row.get("next_run")
    assert final.get("trigger") == row.get("trigger")
    assert "retry_at" not in final
    again._callback = AsyncMock()
    await again._tick()
    again._callback.assert_not_awaited()


@pytest.mark.parametrize("edit", [{"channel_id": "new"}, {"max_retries": 4},
                                  {"run_at": "2028-01-01T00:00:00+00:00"}])
async def test_edit_during_one_time_run_consumes_only_its_original_slot(clock, boot, edit):
    scheduler = boot()
    row = await scheduler.add("once", "workflow", "chat", steps=[{"tool_name": "get_time"}],
                              run_at=clock.instant.isoformat())

    async def move(run):
        await scheduler.update(run["id"], **edit)

    scheduler._callback = move
    await scheduler._tick()
    [current] = scheduler.list_all()
    assert "run_binding" not in current and current["settlement"] == "success"
    assert current["last_run_binding"]["generation"] == row["_generation"]
    assert current.get("next_run") == edit.get("run_at")
    if "channel_id" in edit:
        assert current["_generation"] != row["_generation"]
    scheduler._callback = AsyncMock()
    await scheduler._tick()
    scheduler._callback.assert_not_awaited()
    restarted = boot()
    assert restarted.list_all() == [current]


@pytest.mark.parametrize("action", ["reminder", "digest", "workflow"])
@pytest.mark.parametrize("downtime", [False, True])
async def test_last_zoned_date_is_not_corrupt_after_downtime(boot, clock, action, downtime):
    scheduler = boot()
    payload = {"steps": [{"tool_name": "get_time"}]} if action == "workflow" else {}
    row = await scheduler.add("last", action, "chat", cron="0 9 31 12 * 0 2026",
                              cron_timezone="Asia/Tokyo", **payload)
    clock.instant = datetime.fromisoformat(row["next_run"]) + timedelta(minutes=5 * downtime)
    scheduler = boot()
    scheduler._callback = AsyncMock()
    await scheduler._publish(scheduler.list_all())
    await scheduler._tick()
    manual = downtime and action == "workflow"
    assert scheduler._callback.await_count == int(not manual)
    [current] = scheduler.list_all()
    assert not {"next_run", "inert_reason"} & current.keys()
    assert bool(current.get("recovery_required")) == manual
    if downtime:
        assert current["missed_run"]["missed_count"] == 1
    again = boot()
    again._callback = AsyncMock()
    await again._tick()
    again._callback.assert_not_awaited()


@pytest.mark.parametrize("edit", ["move", "reset"])
@pytest.mark.parametrize("retry", [False, True])
async def test_edit_cannot_rearm_an_unknown_effect(boot, clock, edit, retry):
    scheduler = boot()
    row = await scheduler.add("effect", "workflow", "chat", steps=[{"tool_name": "get_time"}],
                              run_at=clock.instant.isoformat(), max_retries=2)
    if retry:
        scheduler._callback = AsyncMock(side_effect=RuntimeError("try again"))
        await scheduler._tick()
        clock.instant = datetime.fromisoformat(scheduler.list_all()[0]["retry_at"])

    async def uncertain(run):
        if edit == "move":
            await scheduler.update(run["id"], channel_id="other")
        else:
            await scheduler.reset_failures(run["id"])
        raise engine.NonRetryableScheduleError("unknown effect")

    scheduler._callback = uncertain
    await scheduler._tick()
    [current] = scheduler.list_all()
    assert current["id"] == row["id"] and current["settlement"] == "unknown"
    assert not {"retry_at", "next_run", "_not_replayable"} & current.keys()
    scheduler._callback = AsyncMock()
    await scheduler._tick()
    scheduler._callback.assert_not_awaited()


@pytest.mark.parametrize("crash", [True, False, "legacy"])
async def test_interruption_after_retiming_settles_the_old_binding_only(boot, clock, crash):
    scheduler = boot()
    await scheduler.add("once", "workflow", "chat", steps=[{"tool_name": "get_time"}],
                        run_at=clock.instant.isoformat())
    later = clock.instant + timedelta(days=1)
    snapshot = None

    async def replace(run):
        nonlocal snapshot
        await scheduler.update(run["id"], run_at=later.isoformat())
        if crash == "legacy":
            # Desktop 1.13.1 dropped the start stamp but kept the binding.
            rows = scheduler.list_all()
            rows[0].pop("run_started_at")
            rows[0].pop("_retimed_run")
            await scheduler._publish(rows)
        snapshot = scheduler.data_path.read_bytes()
        raise asyncio.CancelledError

    scheduler._callback = replace
    await scheduler._tick()
    if crash:
        scheduler.data_path.write_bytes(snapshot)
    restarted = boot()
    await restarted._tick()
    [row] = restarted.list_all()
    assert row["settlement"] == "unknown" and not row.get("paused")
    assert not {"_retimed_run", "run_binding", "run_started_at"} & row.keys()
    assert row["next_run"] == later.isoformat()
    [unknown] = await restarted.history.query(status="unknown")
    assert unknown["run_binding"] == row["last_run_binding"]
    clock.instant = later
    restarted._callback = AsyncMock()
    await restarted._tick()
    restarted._callback.assert_awaited_once()


@pytest.mark.parametrize("phase", ["reservation", "admission", "settled"])
async def test_last_cron_date_survives_quit_before_dispatch(boot, clock, phase):
    scheduler = boot()
    row = await scheduler.add("last", "reminder", "chat", cron="0 9 31 12 * 0 2026",
                              cron_timezone="Asia/Tokyo")
    clock.instant = datetime.fromisoformat(row["next_run"])
    publish = scheduler._publish
    writes = 0

    async def interrupt(candidate):
        nonlocal writes
        await publish(candidate)
        writes += 1
        if (writes == 1 and phase == "reservation") or (writes == 2 and phase == "admission"):
            raise asyncio.CancelledError

    scheduler._publish = interrupt
    callback = AsyncMock()
    scheduler._callback = callback
    if phase == "reservation":
        with pytest.raises(asyncio.CancelledError):
            await scheduler._tick()
    else:
        await scheduler._tick()
    assert callback.await_count == int(phase == "settled")
    clock.instant += timedelta(minutes=2)
    restarted = boot()
    restarted._callback = callback
    await restarted._tick()
    await restarted._tick()
    callback.assert_awaited_once()
    assert "next_run" not in boot().list_all()[0]


async def test_resume_after_the_last_date_does_not_rearm_or_raise(boot, clock):
    scheduler = boot()
    row = await scheduler.add("last", "reminder", "chat", cron="0 9 31 12 * 0 2026")
    await scheduler.update(row["id"], paused=True)
    clock.instant = datetime(2027, 1, 1, tzinfo=UTC)
    resumed = await scheduler.update(row["id"], paused=False)
    assert not resumed["paused"] and "next_run" not in resumed
    assert boot().list_all() == [resumed]


def test_recovery_counts_repeated_wall_hour_as_preview_does():
    row = {"action": "reminder", "cron": "30 1 * * *", "timezone": "America/New_York",
           "next_run": "2026-11-01T05:30:00+00:00"}
    recover_due(row, datetime(2026, 11, 1, 7, tzinfo=UTC))
    assert row["missed_run"]["missed_count"] == 1
