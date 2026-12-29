"""Odin #936/#937: Desktop's extra run markers must not change who gets to order.

Carry the scheduled cases from v4.46.1's test_native_sound. Use the real file-backed
scheduler, scheduled workflow and SoundStudio; no provider, agent model or chat is live.
"""
from __future__ import annotations

import asyncio
import shutil
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.scheduler.scheduler import Scheduler
from src.tools.execution_outcome import OrderEvidence, order_evidence
from src.tools.result_validator import ToolResult
from src.tools.sound import ClipLibrary, Order, SoundError, SoundStudio
from tests.desktop_adapters.carry_4410 import scheduled_events
from tests.fakes.sound import FakeSound

VOICE = {"tool_name": "audio_library", "tool_input": {
    "action": "save_voice", "description": "A calm voice.", "script": "Good evening."}}
RAIN = {"tool_name": "generate_audio", "tool_input": {
    "description": "Rain", "seconds": 1, "post": False}}
OTHER = {"tool_name": "run_command", "tool_input": {"command": "send-report"}}
FAILS = {"tool_name": "no_such_tool", "tool_input": {}}
TRIGGER = {"source": "generic", "event": "voice"}
NEW_TIME = "2099-01-01T08:00:00+00:00"
RECURRING = [{"cron": "0 8 * * *"}, {"trigger": TRIGGER}]


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        now_utc = datetime(2030, 1, 2, 10, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.now_utc.astimezone(tz) if tz else cls.now_utc.replace(tzinfo=None)

    monkeypatch.setattr("src.scheduler.scheduler.datetime", Clock)
    return Clock


@pytest.fixture
def openai():
    return FakeSound()


@pytest.fixture
async def studio(tmp_path, openai):
    studio = SoundStudio(
        backend=openai, library=ClipLibrary(tmp_path / "data"),
        get_config=lambda: SimpleNamespace(openai_codex=SimpleNamespace(enabled=True)),
        get_workspace=lambda: str(tmp_path),
    )
    yield studio
    await studio.close()


async def save(studio):
    fields = VOICE["tool_input"]
    return await studio.save_voice(fields["description"], fields["script"])


@pytest.fixture
def report():
    return SimpleNamespace(during=None, destinations=[], other=AsyncMock(), post=AsyncMock())


@pytest.fixture
def scheduler(tmp_path, studio, report, clock):
    async def dispatch(message, name, fields):
        try:
            if name == "audio_library":
                await save(studio)
            elif name == "generate_audio":
                clip = await studio.make(Order.read(fields))
                if fields.get("post"):
                    await report.post(message, clip)
            elif name == "run_command":
                await report.other(fields)
            else:
                return ToolResult(output="Unknown tool", ok=False, tool_name=name)
        except SoundError as exc:
            return ToolResult(output=str(exc), ok=False, uncertain_outcome=exc.sent, tool_name=name)
        return ToolResult(output="Done", ok=True, tool_name=name)

    async def publish(message, _text):
        report.destinations.append(message.conversation_id)
        if report.during:
            hook, report.during = report.during, None
            await hook()

    def start(filename="schedules.json"):
        timer = Scheduler(str(tmp_path / filename), desktop_recovery=True)
        timer._callback = scheduled_events(dispatch, publish)._on_scheduled_task
        return timer

    return start


@pytest.mark.parametrize("timing", RECURRING, ids=["cron", "trigger"])
@pytest.mark.parametrize("outcome", ["accepted", "unclear", "refused"])
@pytest.mark.parametrize("crash", [False, True], ids=["cancel", "crash"])
async def test_interrupted_retry_only_replays_a_refusal(
    scheduler, openai, report, clock, timing, outcome, crash,
):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=1, **timing)
    openai.fail["create_voice"] = [SoundError("Refused")]
    await timer.run_now(row["id"])
    [waiting] = timer.list_all()
    clock.now_utc = datetime.fromisoformat(waiting["retry_at"])
    if outcome != "accepted":
        openai.fail["create_voice"] = [SoundError(outcome, sent=outcome == "unclear")]

    async def interrupt():
        await timer.update(row["id"], channel_id="778")
        # Read the crash image before Desktop can reconcile cancellation on disk.
        if crash:
            shutil.copyfile(timer.data_path, timer.data_path.with_name("crash.json"))
        raise asyncio.CancelledError

    report.during = interrupt
    await timer._tick()
    assert report.destinations == ["777", "777"]
    timer = scheduler("crash.json" if crash else "schedules.json")
    [kept] = timer.list_all()
    assert kept["settlement"] == "unknown" and "run_binding" not in kept
    assert kept["last_run_binding"]["conversation_id"] == "777"
    assert kept["channel_id"] == "778" and kept.get("next_run") == row.get("next_run")
    assert bool(kept.get("retry_at")) == (outcome == "refused")
    if outcome == "refused":
        assert kept["retry_at"] == waiting["retry_at"] and kept["retry_count"] == 1
    await timer._tick()
    assert len(openai.asked) == 2 + (outcome == "refused")
    assert len(openai.saved["one"]) == (outcome != "unclear")
    if "trigger" in timing:
        assert await timer.fire_triggers("generic", TRIGGER) == 1
    else:
        clock.now_utc = datetime.fromisoformat(kept["next_run"])
        await timer._tick()
    assert report.destinations[-1] == "778"
    assert len(openai.saved["one"]) == 1 + (outcome != "unclear")


@pytest.mark.parametrize("timing", RECURRING, ids=["cron", "trigger"])
@pytest.mark.parametrize("step, function", [(VOICE, "create_voice"), (RAIN, "generate_audio")])
async def test_uncertain_order_only_spends_its_own_run(
    scheduler, openai, clock, timing, step, function,
):
    timer = scheduler()
    row = await timer.add("Order", "workflow", "777", steps=[step], max_retries=2, **timing)
    openai.fail[function] = [SoundError("No answer", sent=True)]

    async def regular_run():
        if "trigger" in timing:
            assert await timer.fire_triggers("generic", TRIGGER) == 1
        else:
            clock.now_utc = datetime.fromisoformat(timer.list_all()[0]["next_run"])
            await timer._tick()

    await regular_run()
    timer = scheduler()
    [kept] = timer.list_all()
    assert kept["settlement"] == "unknown" and "retry_at" not in kept
    assert not kept.get("paused") and not kept.get("inert_reason")
    assert (await timer.history.query(row["id"]))[0]["status"] == "unknown"
    clock.now_utc += timedelta(minutes=2)
    await timer._tick()
    assert len(openai.asked) == 1
    await regular_run()
    assert len(openai.asked) == 2 and timer.list_all()[0]["settlement"] == "success"


@pytest.mark.parametrize("other", ["before", "after", "earlier-order", "later-order"])
async def test_refusal_cannot_clear_another_steps_restart_guard(
    scheduler, openai, report, clock, other,
):
    timer = scheduler()
    row = await timer.add("Mixed", "workflow", "777", steps=[VOICE], max_retries=1,
                          trigger=TRIGGER)
    openai.fail["create_voice"] = [SoundError("Refused"), SoundError("Refused")]
    await timer.run_now(row["id"])
    clock.now_utc += timedelta(minutes=1)
    refused = {**VOICE, "on_failure": "continue"}
    steps = {"before": [OTHER, VOICE], "after": [refused, OTHER],
             "earlier-order": [RAIN, VOICE], "later-order": [refused, RAIN]}[other]
    await timer.update(row["id"], steps=steps)

    async def interrupt():
        raise asyncio.CancelledError

    report.during = interrupt
    await timer._tick()
    assert len(report.destinations) == 2
    restarted = scheduler()
    assert "retry_at" not in restarted.list_all()[0]
    await restarted._tick()
    assert [name for name, *_ in openai.asked].count("create_voice") == 2
    assert len(openai.orders()) == other.endswith("-order")
    assert report.other.await_count == (other in {"before", "after"})


async def test_crash_at_dispatch_after_a_refusal_cannot_replay_the_new_order(
    scheduler, openai, clock,
):
    timer = scheduler()
    await timer.add("Unrelated", "workflow", "778", steps=[RAIN], trigger=TRIGGER)
    [other] = timer.list_all()
    row = await timer.add("Mixed", "workflow", "777", steps=[VOICE], max_retries=1,
                          trigger=TRIGGER)
    openai.fail["create_voice"] = [SoundError("Refused"), SoundError("Refused")]
    await timer.run_now(row["id"])
    clock.now_utc += timedelta(minutes=1)
    await timer.update(row["id"], steps=[{**VOICE, "on_failure": "continue"}, RAIN])

    def snapshot(name):
        if name == "generate_audio":
            shutil.copyfile(timer.data_path, timer.data_path.with_name("dispatch.json"))

    openai.before = snapshot
    await timer._tick()
    # No report or settlement had run yet when the backend received the second request.
    restarted = scheduler("dispatch.json")
    unrelated, kept = restarted.list_all()
    assert unrelated == other
    assert kept["settlement"] == "unknown" and "retry_at" not in kept
    await restarted._tick()
    assert [name for name, *_ in openai.asked] == ["create_voice", "create_voice", "generate_audio"]


@pytest.mark.parametrize("mode", ["once", "cron", "trigger", "manual"])
@pytest.mark.parametrize("retry", [False, True], ids=["first", "retry"])
@pytest.mark.parametrize("outcome", ["refused", "accepted", "unclear"])
@pytest.mark.parametrize("edit", ["destination", "time", "pause", "reset"])
async def test_edited_order_settles_only_its_own_time(
    openai, scheduler, report, clock, mode, retry, outcome, edit,
):
    timer = scheduler()
    timing = {"once": {"run_at": clock.now_utc.isoformat()}, "cron": {"cron": "1 * * * *"},
              "trigger": {"trigger": TRIGGER}, "manual": {"run_at": NEW_TIME}}[mode]
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=2,
                          retry_backoff_seconds=15, **timing)
    if mode == "cron":
        clock.now_utc += timedelta(minutes=1)

    async def first():
        if mode == "manual":
            await timer.run_now(row["id"])
        elif mode == "trigger":
            await timer.fire_triggers("generic", TRIGGER)
        else:
            await timer._tick()

    if retry:
        openai.fail["create_voice"] = [SoundError("Refused")]
        await first()
        clock.now_utc += timedelta(seconds=15)
    if outcome != "accepted":
        openai.fail["create_voice"] = [SoundError(outcome, sent=outcome == "unclear")]
    before = {}

    async def change():
        before.update(timer.list_all()[0])
        if edit == "reset":
            await timer.reset_failures(row["id"])
        elif edit == "pause":
            await timer.update(row["id"], paused=True)
        elif edit == "time":
            await timer.update(row["id"], run_at="2080-03-04T00:00:00Z")
        else:
            await timer.update(row["id"], channel_id="778")

    report.during = change
    await (timer._tick() if retry else first())
    timer = scheduler()
    [kept] = timer.list_all()
    assert before["run_binding"] == kept["last_run_binding"]
    markers = {"run_started_at", "run_binding", "_ordering_retry_at", "_refused_retry_at"}
    assert markers.isdisjoint(kept)
    assert len(openai.asked) == 1 + retry
    assert bool(kept.get("paused")) == (edit == "pause")
    if edit == "time":
        assert kept["next_run"] == "2080-03-04T00:00:00+00:00" and "retry_at" not in kept
    elif mode == "cron":
        assert kept["next_run"] == before["next_run"]
    elif mode == "trigger":
        assert kept["trigger"] == TRIGGER
    if edit == "reset":
        assert not kept["last_error"] and "retry_at" not in kept
    if edit == "destination":
        assert kept["channel_id"] == "778" and kept["_generation"] != before["_generation"]
    if outcome != "refused":
        assert "retry_at" not in kept
        if mode == "once" and edit != "time":
            assert "next_run" not in kept
    if outcome == "refused" and edit == "destination":
        delay = timedelta(seconds=30 if retry else 15)
        assert datetime.fromisoformat(kept["retry_at"]) == clock.now_utc + delay
        assert kept["retry_count"] == kept["consecutive_failures"] == 1 + retry
        await timer._tick()
        assert len(openai.asked) == 1 + retry
        clock.now_utc += delay
        await timer._tick()
        assert len(openai.saved["one"]) == 1 and report.destinations[-1] == "778"
    else:
        await timer._tick()
        # Reset cancels a pending retry, not an unspent, still-due first slot.
        still_due = outcome == "refused" and edit == "reset" and mode == "once" and not retry
        assert len(openai.asked) == 1 + retry + still_due


@pytest.mark.parametrize("timing, event", [
    ({"cron": "0 8 * * *"}, False), ({"run_at": NEW_TIME}, False),
    ({"trigger": TRIGGER}, False), ({"trigger": TRIGGER}, True),
], ids=["cron-run", "once-run", "trigger-run", "second-event"])
@pytest.mark.parametrize("change", ["restart", "destination", "steps"])
async def test_pending_retry_cannot_repeat_a_manual_order_or_second_event(
    scheduler, openai, report, clock, timing, event, change,
):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=1, **timing)

    async def fire():
        if event:
            await timer.fire_triggers("generic", TRIGGER)
        else:
            await timer.run_now(row["id"])

    openai.fail["create_voice"] = [SoundError("Refused")]
    await fire()
    retry_at = datetime.fromisoformat(timer.list_all()[0]["retry_at"])
    assert retry_at > clock.now_utc and not openai.saved["one"]

    async def interrupt():
        if change == "restart":
            raise asyncio.CancelledError
        if change == "destination":
            await timer.update(row["id"], channel_id="778")
        else:
            await timer.update(row["id"], steps=[VOICE, RAIN])

    report.during = interrupt
    if change == "restart":
        with pytest.raises(asyncio.CancelledError):
            await fire()
        timer = scheduler()
    else:
        await fire()
    assert len(openai.saved["one"]) == 1 and len(report.destinations) == 2
    clock.now_utc = retry_at
    await timer._tick()
    assert len(openai.saved["one"]) == 1 and len(openai.asked) == 2


async def test_reset_after_refused_early_run_preserves_the_appointment(scheduler, openai, clock):
    timer = scheduler()
    later = clock.now_utc + timedelta(hours=1)
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=1,
                          run_at=later.isoformat())
    openai.fail["create_voice"] = [SoundError("Refused")]
    assert (await timer.run_now(row["id"]))["status"] == "failure"
    assert timer.list_all()[0]["retry_at"]
    await timer.reset_failures(row["id"])
    timer = scheduler()
    assert timer.list_all()[0]["next_run"] == later.isoformat()
    clock.now_utc = later
    await timer._tick()
    assert len(openai.saved["one"]) == 1 and timer.list_all() == []


@pytest.mark.parametrize("reset", [False, True])
async def test_moving_report_cannot_revive_exhausted_or_reset_retries(
    scheduler, openai, report, clock, reset,
):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=1 + reset,
                          run_at=clock.now_utc.isoformat())
    openai.fail["create_voice"] = [SoundError("Refused"), SoundError("Refused")]
    await timer._tick()
    clock.now_utc += timedelta(minutes=1)

    async def move():
        if reset:
            await timer.reset_failures(row["id"])
        await timer.update(row["id"], channel_id="778")

    report.during = move
    await timer._tick()
    timer = scheduler()
    [kept] = timer.list_all()
    assert kept["channel_id"] == "778" and len(openai.asked) == 2
    assert "retry_at" not in kept and "next_run" not in kept
    assert kept["consecutive_failures"] == (0 if reset else 2)
    await timer._tick()
    assert not openai.saved["one"]


@pytest.mark.parametrize("edit, next_run", [
    ({"max_retries": 0}, None), ({"channel_id": "778"}, None),
    ({"run_at": NEW_TIME}, NEW_TIME),
])
async def test_edit_while_ordering_does_not_repeat_the_original_slot(
    scheduler, openai, report, clock, edit, next_run,
):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=1,
                          run_at=(clock.now_utc - timedelta(seconds=2)).isoformat())

    async def change():
        await timer.update(row["id"], **edit)

    report.during = change
    await timer._tick()
    await timer._tick()
    assert len(openai.saved["one"]) == 1
    [kept] = timer.list_all()
    assert kept.get("next_run") == next_run


@pytest.mark.parametrize("timing", RECURRING, ids=["cron", "trigger"])
@pytest.mark.parametrize("late", [False, True], ids=["during-history", "after-history"])
async def test_retry_and_its_leftover_agent_cannot_both_order(
    scheduler, openai, clock, studio, timing, late, monkeypatch,
):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=2, **timing)
    openai.fail["create_voice"] = [SoundError("Refused")]
    await timer.run_now(row["id"])
    clock.now_utc += timedelta(minutes=1)
    release = asyncio.Event()

    async def agent():
        await release.wait()
        return await save(studio)

    workers = []

    async def timeout(_row):
        workers.append(asyncio.create_task(agent()))
        raise TimeoutError("Agent still working")

    record = timer.history.record

    async def recording(**fields):
        await timer.update(row["id"], channel_id="778")
        if not late:
            release.set()
            await workers[0]
        await record(**fields)

    timer._callback = timeout
    monkeypatch.setattr(timer.history, "record", recording)
    await timer._tick()
    timer = scheduler()
    [kept] = timer.list_all()
    assert bool(kept.get("retry_at")) is late
    await timer._tick()
    release.set()
    if late:
        with pytest.raises(SoundError, match="nothing was ordered here"):
            await workers[0]
    else:
        await workers[0]
    assert len(openai.saved["one"]) == 1


@pytest.mark.parametrize("edit, retries, replay", [
    ({}, 0, False), ({}, 1, True), ({"channel_id": "778"}, 0, True),
    ({"channel_id": "778"}, 1, True), ({"paused": True}, 1, False),
    ({"run_at": NEW_TIME}, 1, False), ("reset", 0, True),
])
@pytest.mark.parametrize("late", [False, True], ids=["agent-first", "replay-first"])
async def test_agent_only_orders_if_its_timed_out_run_is_not_repeated(
    scheduler, studio, openai, clock, edit, retries, replay, late,
):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=retries,
                          run_at=clock.now_utc.isoformat())
    release = asyncio.Event()

    async def agent():
        await release.wait()
        return await save(studio)

    workers = []
    workflow = timer._callback

    async def timeout(_row):
        workers.append(asyncio.create_task(agent()))
        if edit == "reset":
            await timer.reset_failures(row["id"])
        elif edit:
            await timer.update(row["id"], **edit)
        raise TimeoutError("Agent still working")

    timer._callback = timeout
    await timer._tick()
    timer._callback = workflow
    clock.now_utc += timedelta(minutes=1)
    if late:
        await timer._tick()
        assert len(openai.saved["one"]) == int(replay)
    release.set()
    if replay:
        with pytest.raises(SoundError, match="is being repeated, so nothing was ordered here"):
            await workers[0]
    else:
        await workers[0]
    await timer._tick()
    assert len(openai.saved["one"]) == 1
    assert len(await timer.history.query()) == 1 + int(replay)


async def test_agent_already_ordering_at_timeout_is_not_retried(scheduler, studio, openai):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=2,
                          trigger=TRIGGER)
    openai.hold["create_voice"] = answered = asyncio.Event()
    started = asyncio.Event()
    openai.before = lambda _name: started.set()
    workers = []

    async def timeout(_row):
        workers.append(asyncio.create_task(save(studio)))
        await asyncio.wait_for(started.wait(), 5)
        raise TimeoutError("Agent still working")

    timer._callback = timeout
    await timer.run_now(row["id"])
    answered.set()
    await workers[0]
    [kept] = timer.list_all()
    assert "already ordered something" in kept["last_error"] and "retry_at" not in kept
    assert len(openai.saved["one"]) == 1


async def test_stopping_retry_while_agent_waits_to_mark_it_prevents_dispatch(
    scheduler, studio, openai, clock,
):
    timer = scheduler()
    row = await timer.add("Voice", "workflow", "777", steps=[VOICE], max_retries=1,
                          trigger=TRIGGER)
    openai.fail["create_voice"] = [SoundError("Refused")]
    await timer.run_now(row["id"])
    clock.now_utc = datetime.fromisoformat(timer.list_all()[0]["retry_at"])
    asked = len(openai.asked)
    started, stopping = asyncio.Event(), asyncio.Event()
    workers = []

    async def order():
        await stopping.wait()
        # The scheduler holds its lock while it writes the interrupted run.
        assert timer._lock.locked() and not order_evidence.get().repeated
        await save(studio)

    async def dispatch(_row):
        workers.append((order_evidence.get(), asyncio.create_task(order())))
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()

    timer._callback = dispatch
    await timer._tick(wait=False)
    try:
        await asyncio.wait_for(started.wait(), 5)
    finally:
        await timer.stop()
    [(run, agent)] = workers
    with pytest.raises(SoundError, match="nothing was ordered here"):
        await agent
    assert run.orders == 0 and len(openai.asked) == asked
    assert "_ordering_retry_at" not in timer.list_all()[0]


async def test_no_dispatch_before_the_retry_guard_is_durable(studio, openai):
    marked = asyncio.Event()
    both_started = asyncio.Event()

    async def guard(run):
        if run.orders == 2:
            both_started.set()
        await marked.wait()

    run = OrderEvidence(mark_retry=guard)
    token = order_evidence.set(run)
    try:
        both = [asyncio.create_task(save(studio)) for _ in range(2)]
        await asyncio.wait_for(both_started.wait(), 5)
        assert not openai.asked
        marked.set()
        await asyncio.gather(*both)
        run.mark_retry = AsyncMock(side_effect=OSError("no space left"))
        with pytest.raises(OSError, match="no space left"):
            await save(studio)
        assert len(openai.asked) == run.orders == 2
    finally:
        order_evidence.reset(token)


@pytest.mark.parametrize("steps, offline", [
    ([RAIN], True), ([RAIN, FAILS], False), ([VOICE, FAILS], False),
    ([{**RAIN, "tool_input": {**RAIN["tool_input"], "post": True},
       "on_failure": "continue"}], True),
    (None, True),
], ids=["report", "later-step", "voice", "clip-and-report", "single-check"])
async def test_later_failure_never_replays_an_order(scheduler, report, openai, steps, offline):
    timer = scheduler()
    row = await timer.add("Order", "workflow", "777", steps=steps or [RAIN], max_retries=2,
                          trigger=TRIGGER)
    if steps is None:
        # As in Odin's callback-level test: new check definitions only admit shell tools.
        callback = timer._callback

        async def check(schedule):
            await callback({**schedule, "action": "check", **RAIN})

        timer._callback = check
    if offline:
        report.during = AsyncMock(side_effect=OSError("Cannot post report"))
        report.post.side_effect = OSError("Cannot post clip")
    await timer.run_now(row["id"])
    [kept] = timer.list_all()
    assert "already ordered something" in kept["last_error"] and "retry_at" not in kept
    assert kept["settlement"] == "failure" and not kept.get("paused")
    assert len(openai.orders()) + len(openai.saved["one"]) == 1
    assert order_evidence.get() is None


async def test_explicit_refusal_keeps_retries_and_the_next_run_is_clean(scheduler, openai, clock):
    timer = scheduler()
    row = await timer.add("Rain", "workflow", "777", steps=[RAIN], max_retries=2, trigger=TRIGGER)
    openai.fail["generate_audio"] = [SoundError("Refused")]
    await timer.run_now(row["id"])
    [waiting] = timer.list_all()
    assert waiting["last_error"] and waiting["retry_at"]
    clock.now_utc = datetime.fromisoformat(waiting["retry_at"])
    await timer._tick()
    [kept] = timer.list_all()
    assert not kept["last_error"] and "retry_at" not in kept and kept["settlement"] == "success"
    assert len(openai.orders()) == 2 and len(openai.audio) == 1
