"""Backfill publication must settle off-loop without racing live usage observers."""

import asyncio
import json
import threading
from contextlib import closing

import pytest

from tests.test_usage_rollup import make_rollup, turn_record


@pytest.mark.asyncio
@pytest.mark.parametrize("with_source", [False, True])
async def test_backfill_publication_settles_off_loop_before_stop(
    tmp_path, monkeypatch, with_source,
):
    rollup = make_rollup(tmp_path)
    rollup.audit = None
    if with_source:
        path = rollup.trajectory_directory / "turns.jsonl"
        path.write_text(json.dumps(turn_record()) + "\n")
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    started = asyncio.Event()
    release = threading.Event()
    publish = rollup._set_backfill_state

    def blocked(complete):
        loop.call_soon_threadsafe(started.set)
        assert threading.get_ident() != loop_thread
        assert release.wait(5)
        publish(complete)

    monkeypatch.setattr(rollup, "_set_backfill_state", blocked)
    await rollup.start()
    task = rollup._task
    stopping = None
    try:
        await asyncio.wait_for(started.wait(), 5)
        stopping = asyncio.create_task(rollup.stop())
        await asyncio.sleep(0)  # stop requests cancellation of the running pass
        await asyncio.sleep(0)  # the pass must not abandon its SQLite worker
        assert task.cancelling() and not task.done()
    finally:
        release.set()
        if stopping is None:
            await rollup.stop()
        else:
            await stopping
    assert task.cancelled()
    with closing(rollup._ro_connect()) as db:
        meta = dict(db.execute("SELECT key,value FROM usage_meta"))
        assert meta["backfill_complete"] == "1"
        assert float(meta["backfill_checked_at"]) > 0
        assert db.execute("SELECT count(*) FROM turn_facts").fetchone()[0] == int(with_source)


@pytest.mark.asyncio
async def test_backfill_publication_serializes_with_live_observers(tmp_path, monkeypatch):
    rollup = make_rollup(tmp_path)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    publishing = asyncio.Event()
    observing = asyncio.Event()
    release = threading.Event()
    publish = rollup._set_backfill_state
    ingest = rollup._ingest_trajectory

    def hold_publication(complete):
        with rollup._lock:
            loop.call_soon_threadsafe(publishing.set)
            assert threading.get_ident() != loop_thread
            assert release.wait(5)
            publish(complete)

    def live_ingest(*args, **kwargs):
        loop.call_soon_threadsafe(observing.set)
        return ingest(*args, **kwargs)

    monkeypatch.setattr(rollup, "_set_backfill_state", hold_publication)
    monkeypatch.setattr(rollup, "_ingest_trajectory", live_ingest)
    backfill = asyncio.create_task(rollup._one_backfill_pass())
    try:
        await asyncio.wait_for(publishing.wait(), 5)
        for message_id in ("one", "two", "one"):
            rollup.schedule_trajectory(turn_record(message_id), "turn")
        await asyncio.wait_for(observing.wait(), 5)
        assert not backfill.done()
    finally:
        release.set()
        await rollup.stop()
        complete = await backfill
    assert complete is True
    with closing(rollup._ro_connect()) as db:
        assert db.execute("SELECT count(*) FROM turn_facts").fetchone()[0] == 2
        meta = dict(db.execute("SELECT key,value FROM usage_meta"))
        assert meta["backfill_complete"] == "1"
