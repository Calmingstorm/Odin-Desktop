"""Odin's admission and interrupted retry cases, added since the pinned corpus."""
import asyncio

import pytest

from src.scheduler.scheduler import ConnectionAvailability, ConnectionReason, Scheduler


@pytest.mark.parametrize("edit", [{"max_retries": 0}, {"channel_id": "2"},
                                  {"run_at": "2999-01-01T00:00:00+00:00"}])
async def test_edit_during_success_does_not_repeat_a_one_time_run(tmp_path, edit):
    path = str(tmp_path / "schedules.json")
    scheduler = Scheduler(path)
    await scheduler.add("once", "workflow", "1", steps=[{"tool_name": "get_time"}],
                        max_retries=1, run_at="2000-01-01T00:00:00Z")
    calls = []

    async def callback(record):
        calls.append(record["id"])
        await scheduler.update(record["id"], **edit)

    scheduler._callback = callback
    await scheduler._tick()
    scheduler = Scheduler(path)
    scheduler._callback = callback
    await scheduler._tick()
    assert len(calls) == 1
    [kept] = scheduler.list_all()
    assert kept.get("next_run") == edit.get("run_at")


@pytest.mark.parametrize("timing", [
    {"run_at": "2000-01-01T00:00:00Z"}, {"cron": "0 8 * * *"}, {"trigger": {"source": "github"}},
])
async def test_successful_retry_during_edit_clears_previous_failure(tmp_path, timing):
    path = str(tmp_path / "schedules.json")
    scheduler = Scheduler(path)
    row = await scheduler.add("retry", "workflow", "1", steps=[{"tool_name": "get_time"}],
                              max_retries=1, **timing)
    calls = []

    async def callback(record):
        calls.append(record["id"])
        if len(calls) == 1:
            raise RuntimeError("retry me")
        await scheduler.update(record["id"], max_retries=5)

    scheduler._callback = callback
    scheduler._compute_retry_at = lambda _record: "2000-01-01T00:00:00Z"
    await scheduler.run_now(row["id"])
    [failed] = scheduler.list_all()
    assert failed["last_error"] and failed["last_error_at"]
    assert failed["consecutive_failures"] == failed["retry_count"] == 1
    await scheduler._tick()
    restarted = Scheduler(path)
    [kept] = restarted.list_all()
    assert kept["last_error"] is None and kept["last_error_at"] is None
    assert kept["consecutive_failures"] == kept["retry_count"] == 0
    assert kept["max_retries"] == 5 and "retry_at" not in kept
    assert kept.get("next_run") == (None if row["one_time"] else row.get("next_run"))
    restarted._callback = callback
    await restarted._tick()
    assert len(calls) == 2


@pytest.mark.parametrize("timing", [{"cron": "0 8 * * *"}, {"trigger": {"source": "github"}}])
@pytest.mark.parametrize("action, replay", [
    ("workflow", False), ("reminder", True), ("digest", True),
])
async def test_interrupted_retry_replay_and_regular_timing(tmp_path, timing, action, replay):
    path = str(tmp_path / "schedules.json")
    scheduler = Scheduler(path)
    payload = {"steps": [{"tool_name": "get_time"}]} if action == "workflow" else {}
    row = await scheduler.add("retry", action, "1", max_retries=1, **payload, **timing)
    entered = asyncio.Event()
    calls = []

    async def callback(record):
        calls.append(record["id"])
        if len(calls) == 1:
            raise RuntimeError("retry me")
        if len(calls) == 2:
            entered.set()
            await asyncio.Event().wait()

    scheduler._callback = callback
    scheduler._compute_retry_at = lambda _record: "2000-01-01T00:00:00Z"
    await scheduler.run_now(row["id"])
    await scheduler._tick(wait=False)
    await asyncio.wait_for(entered.wait(), 2)
    await scheduler.stop()

    restarted = Scheduler(path)
    restarted._callback = callback
    await restarted._tick()
    assert len(calls) == (3 if replay else 2)
    [kept] = restarted.list_all()
    assert "retry_at" not in kept
    assert kept.get("next_run") == row.get("next_run")
    assert kept.get("trigger") == row.get("trigger")


@pytest.mark.parametrize("interrupt", ["cancel", "reconnect", "disconnect"])
@pytest.mark.parametrize("timing", [
    {"run_at": "2000-01-01T00:00:00Z"}, {"trigger": {"source": "github"}},
])
async def test_interruption_while_publishing_start_keeps_unstarted_retry(
    tmp_path, timing, interrupt,
):
    path = str(tmp_path / "schedules.json")
    scheduler = Scheduler(path)
    connection = ConnectionAvailability(True, ConnectionReason.AVAILABLE, 1)
    scheduler.set_connection_state_provider(lambda: connection)
    await scheduler.add("retry", "workflow", "1", steps=[{"tool_name": "get_time"}],
                        **timing)
    scheduler._schedules[0]["retry_at"] = "2000-01-01T00:00:00Z"
    before = scheduler.list_all()
    calls = []

    async def callback(record):
        calls.append(record["id"])

    publish = scheduler._publish

    async def interrupt_after_write(candidate):
        nonlocal connection
        await publish(candidate)
        if candidate[0].get("_ordering_retry_at") or candidate[0].get("run_started_at"):
            if interrupt == "cancel":
                raise asyncio.CancelledError
            if interrupt == "reconnect":
                connection = ConnectionAvailability(True, ConnectionReason.AVAILABLE, 2)
            else:
                connection = ConnectionAvailability(False, ConnectionReason.DISCONNECTED, 1)

    scheduler._publish = interrupt_after_write
    scheduler._callback = callback
    await scheduler._tick()
    assert not calls
    restarted = Scheduler(path)
    assert restarted.list_all() == before
    assert await restarted.history.query() == []
    restarted._callback = callback
    await restarted._tick()
    assert len(calls) == 1
