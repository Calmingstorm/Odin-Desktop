"""Desktop live updates with the setting on (Odin 4.35.0 carry): note rules, the
Desktop sender, the off switch, steering, stop, turn end and the engine fence.

Ported from Odin's tests/test_live_updates.py with a recording note sender in
place of the Discord channel and transport. The off path is pinned against
Desktop master separately (test_desktop_live_updates_off_parity), and the real
core path in test_desktop_live_updates_core.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from src.discord import live_updates as lu
from src.discord.channel_state import ChatTurnInbox

# Odin 4.35.3's text (approved by Aaron 2026-12-15), with the Desktop destination.
APPROVED_SECTION = (
    "## Live Updates\n"
    "Only with tool calls in the same response, add one short line in the conversation starting "
    'with "Update: " when you start each stage of the work (for example gathering information, '
    "making changes, checking results), before a step that may take more than about 30 seconds, "
    "and for a verified finding or a change of plan. Several notes per task are normal; only "
    "these notes may announce work and exceed one update per task. Don't add one to every tool "
    "call, and respect requests for silence. No reasoning, private details, questions or "
    "unverified claims. Never send a note alone. Finish the work and answer as usual."
)
ODIN_SECTION = APPROVED_SECTION.replace(
    "one short line in the conversation", "one short public Discord line"
)


class Sender:
    """Records committed notes; a commit can be held open or made to fail."""

    def __init__(self) -> None:
        self.sends: list[dict] = []
        self.hold: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.fail: BaseException | None = None

    async def __call__(self, segment, payload):
        self.entered.set()
        if self.hold is not None:
            await self.hold.wait()
        if self.fail is not None:
            raise self.fail
        self.sends.append({"content": payload, "context": segment.context})


class Setting:
    def __init__(self, on: bool = True) -> None:
        self.on = on

    def __call__(self) -> bool:
        return self.on


CHANNEL = SimpleNamespace(id="c_conversation", name="conversation")


def _segment(*, sender=None, setting=None, inbox=None, cancel=None, context="request-context"):
    hub = lu.LiveUpdateHub()
    sender = sender or Sender()
    hub.bind_sender(sender)
    setting = setting or Setting()
    segment = hub.open_segment(
        channel=CHANNEL,
        generation=hub.current_generation(),
        live=setting,
        turn_id="t1",
        context=context,
    )
    assert segment is not None
    inbox = inbox or ChatTurnInbox()
    segment.bind(lambda: inbox, cancel or asyncio.Event())
    return hub, segment, sender, setting, inbox


def _offer(segment, text: str, *, steer_mark: int = 0) -> None:
    """One batch: the request carried the section, the response had tool calls."""
    segment.request_started()
    segment.request_prompt("SYSTEM", has_tools=True)
    segment.stage(text, steer_mark=steer_mark)
    segment.arm()
    segment.release()
    segment.disarm()


async def _drain(segment) -> None:
    for _ in range(50):
        await asyncio.sleep(0)
        worker, send = segment._worker, segment._send
        if (worker is None or worker.done()) and (send is None or send.done()):
            return


# -- the section and the note rule ------------------------------------------


def test_prompt_section_is_odins_with_the_conversation_wording():
    assert lu.LIVE_UPDATES_SECTION == APPROVED_SECTION
    # The only difference from Odin's approved text is where the note goes.
    assert ODIN_SECTION.startswith("## Live Updates\nOnly with tool calls")
    assert len(ODIN_SECTION) == 625


@pytest.mark.parametrize(
    ("text", "note"),
    [
        ("Update: Checking the uptime now.", "Update: Checking the uptime now."),
        ("  Update: Trimmed.\n", "Update: Trimmed."),
        ("Checking the uptime now.", None),
        ("update: lower case label", None),
        ("**Update:** bold label", None),
        ("Update: one line\nand private reasoning", None),
        ("Update:   ", None),
        ("I think so. Update: mined from prose", None),
        ("", None),
        (None, None),
    ],
)
def test_only_a_whole_single_marked_line_is_a_note(text, note):
    assert lu.public_note(text) == note


def test_merge_keeps_newest_whole_notes_and_drops_oversized():
    small = ["Update: a", "Update: b", "Update: c"]
    assert lu.merge_notes(small) == (small, 0, 0)
    long_note = "Update: " + "x" * 1200
    kept, oversized, overflow = lu.merge_notes([long_note, "Update: newer", long_note])
    assert kept == ["Update: newer", long_note] and overflow == 1 and oversized == 0
    too_big = "Update: " + "y" * 2100
    assert lu.merge_notes([too_big, "Update: fits"]) == (["Update: fits"], 1, 0)


# -- request overlay ---------------------------------------------------------


def test_section_only_on_requests_with_tools_while_on():
    _hub, segment, _sender, setting, _inbox = _segment()
    assert segment.request_prompt("BASE", has_tools=True) == f"BASE\n\n{APPROVED_SECTION}"
    assert segment.attempt_carried is True
    assert segment.request_prompt("BASE", has_tools=False) == "BASE"
    setting.on = False
    assert segment.request_prompt("BASE", has_tools=True) == "BASE"
    assert segment.attempt_carried is False


async def test_a_note_needs_a_request_that_carried_the_section():
    _hub, segment, sender, setting, _inbox = _segment()
    setting.on = False
    segment.request_started()
    segment.request_prompt("SYSTEM", has_tools=True)
    setting.on = True  # back on before the response: still no note
    segment.stage("Update: prepared without the section", steer_mark=0)
    segment.arm()
    segment.release()
    await _drain(segment)
    assert sender.sends == [] and segment.stats["generated"] == 0


# -- posting -----------------------------------------------------------------


async def test_a_note_is_committed_once_with_its_request_context():
    _hub, segment, sender, _s, _inbox = _segment()
    segment.request_started()
    segment.request_prompt("SYSTEM", has_tools=True)
    segment.stage("Update: Stopping the server first.", steer_mark=0)
    segment.arm()
    segment.release()
    segment.release()  # a second sibling: the note goes out once
    segment.disarm()
    await _drain(segment)
    assert sender.sends == [
        {"content": "Stopping the server first.", "context": "request-context"}
    ]
    assert segment.stats["confirmed"] == 1 and segment.stats["submitted"] == 1


async def test_unreleased_or_rejected_batches_post_nothing():
    _hub, segment, sender, _s, _inbox = _segment()
    segment.request_started()
    segment.request_prompt("SYSTEM", has_tools=True)
    segment.stage("Update: never dispatched", steer_mark=0)
    segment.arm()
    segment.disarm()
    segment.stage("Update: batch rejected", steer_mark=0)
    segment.discard("rejected_batch")
    await _drain(segment)
    assert sender.sends == []
    assert segment.stats["dropped_not_dispatched"] == 1
    assert segment.stats["dropped_rejected_batch"] == 1


async def test_secrets_are_scrubbed_and_a_scrub_failure_drops(monkeypatch):
    _hub, segment, sender, _s, _inbox = _segment()
    _offer(segment, "Update: the password=hunter2hunter2 works")
    await _drain(segment)
    assert len(sender.sends) == 1 and "hunter2" not in sender.sends[0]["content"]

    def broken(_text):
        raise RuntimeError("scrubber down")

    monkeypatch.setattr(lu, "scrub_response_secrets", broken)
    _offer(segment, "Update: second note")
    await _drain(segment)
    assert len(sender.sends) == 1 and segment.stats["dropped_scrub_failed"] == 1


async def test_waiting_text_is_bounded_while_a_commit_is_blocked():
    _hub, segment, sender, _s, inbox = _segment()
    sender.hold = asyncio.Event()
    _offer(segment, "Update: first")
    await sender.entered.wait()
    try:
        _offer(segment, "Update: stale")
        inbox.inbox_sequence += 1
        _offer(segment, "Update: " + "x" * 5000, steer_mark=1)
        _offer(segment, "Update: malformed \ud800", steer_mark=1)
        notes = [f"Update: {i} " + "a" * 900 for i in range(10)]
        for note in notes:
            _offer(segment, note, steer_mark=1)
        pending = [c.text for c in segment._pending]
        assert pending == [lu.note_text(n) for n in notes[-2:]]
        assert segment.stats["dropped_steered"] == 1
        assert segment.stats["dropped_oversized"] == 1
        assert segment.stats["dropped_invalid_text"] == 1
        assert segment.stats["dropped_overflow"] == 8
    finally:
        sender.hold.set()
        await _drain(segment)
    assert [s["content"] for s in sender.sends] == [
        "first",
        "\n".join(lu.note_text(n) for n in notes[-2:]),
    ]


async def test_notes_waiting_behind_a_commit_go_out_as_one_message():
    _hub, segment, sender, _s, _inbox = _segment()
    sender.hold = asyncio.Event()
    _offer(segment, "Update: first")
    await sender.entered.wait()
    _offer(segment, "Update: second")
    _offer(segment, "Update: third")
    sender.hold.set()
    await _drain(segment)
    await _drain(segment)
    assert [s["content"] for s in sender.sends] == [
        "first",
        "second\nthird",
    ]
    assert segment.stats["submitted"] == 3 and segment.stats["sends"] == 2


# -- steering, the off switch, stop -------------------------------------------


async def test_a_note_older_than_the_newest_steer_is_dropped():
    inbox = ChatTurnInbox()
    _hub, segment, sender, _s, _inbox = _segment(inbox=inbox)
    inbox.inbox_sequence = 1
    _offer(segment, "Update: I'll use the full dataset next.", steer_mark=0)
    await _drain(segment)
    assert sender.sends == [] and segment.stats["dropped_steered"] == 1
    _offer(segment, "Update: Using the sample as asked.", steer_mark=1)
    await _drain(segment)
    assert [s["content"] for s in sender.sends] == ["Using the sample as asked."]


async def test_steer_between_worker_and_commit_drops_the_whole_stale_send():
    _hub, segment, sender, _s, inbox = _segment()
    _offer(segment, "Update: first stale line")
    _offer(segment, "Update: second stale line")
    await asyncio.sleep(0)
    assert segment._send is not None and not sender.entered.is_set()
    inbox.inbox_sequence += 1
    await _drain(segment)
    assert sender.sends == []
    assert segment.stats["dropped_steered"] == 2 and segment.stats["submitted"] == 0


async def test_a_backlogged_note_is_dropped_when_a_steer_arrives():
    inbox = ChatTurnInbox()
    _hub, segment, sender, _s, _inbox = _segment(inbox=inbox)
    sender.hold = asyncio.Event()
    _offer(segment, "Update: first")
    await sender.entered.wait()
    _offer(segment, "Update: stale plan", steer_mark=0)
    inbox.inbox_sequence = 1
    _offer(segment, "Update: fresh after the steer", steer_mark=1)
    sender.hold.set()
    await _drain(segment)
    await _drain(segment)
    assert [s["content"] for s in sender.sends] == [
        "first",
        "fresh after the steer",
    ]
    assert segment.stats["dropped_steered"] == 1


async def test_off_pauses_notes_and_on_lets_the_segment_continue():
    _hub, segment, sender, setting, _inbox = _segment()
    sender.hold = asyncio.Event()
    _offer(segment, "Update: first")
    await sender.entered.wait()
    _offer(segment, "Update: queued while on")
    setting.on = False
    sender.hold.set()
    await _drain(segment)
    await _drain(segment)
    assert [s["content"] for s in sender.sends] == ["first"]
    assert segment.stats["dropped_paused"] == 1
    _offer(segment, "Update: while off")
    await _drain(segment)
    assert len(sender.sends) == 1
    setting.on = True
    _offer(segment, "Update: back on")
    await _drain(segment)
    assert sender.sends[-1]["content"] == "back on"


async def test_off_between_admission_and_the_commit_drops_it():
    hub, segment, sender, setting, _inbox = _segment()
    _offer(segment, "Update: admitted while on")
    setting.on = False
    await _drain(segment)
    assert sender.sends == [] and segment.stats["dropped_paused"] == 1
    # The send task's own check, immediately before the delivery.
    setting.on = True
    send = hub.start_send(segment, "Update: already handed to the sender", 1)
    setting.on = False
    await asyncio.wait({send})
    assert sender.sends == [] and segment.stats["dropped_before_send"] == 1


async def test_stop_closes_the_segment():
    cancel = asyncio.Event()
    _hub, segment, sender, _s, _inbox = _segment(cancel=cancel)
    cancel.set()
    _offer(segment, "Update: after stop")
    await _drain(segment)
    assert sender.sends == [] and segment.stats["dropped_closed"] == 1


# -- turn end ----------------------------------------------------------------


@pytest.mark.parametrize("ending", ["final", "incomplete", "suspend", "cap", "error"])
async def test_terminal_persistence_cannot_flush_a_waiting_note(ending):
    from src.discord.channel_state import ChannelStateRegistry
    from src.discord.tool_loop import ToolLoopRunner

    _hub, segment, sender, _s, _i = _segment()
    sender.hold = asyncio.Event()
    _offer(segment, "Update: started")
    await sender.entered.wait()
    _offer(segment, "Update: no longer relevant")

    class SavedError(Exception):
        pass

    async def persist(*args, **kwargs):
        # The terminal save yields while the first commit settles. Admission
        # must already have closed at this point.
        sender.hold.set()
        await _drain(segment)
        raise SavedError

    runner = ToolLoopRunner.__new__(ToolLoopRunner)
    runner._channel_state = ChannelStateRegistry()
    runner._turn_recorder = SimpleNamespace(_save_turn_trajectory=persist)
    st = SimpleNamespace(
        _ch_id="c_conversation", _req_id="t", _live_updates=segment, _cancel=asyncio.Event(),
        _trajectory=None, trace=None, chat_cap=1, tools_used_in_loop=["sample"],
        _validation_required=False, continuation_count=0, max_continuations=0,
        durability=SimpleNamespace(suspend=persist), fabrication_retried=True,
        promise_retried=True, unavail_retried=True, hedging_retried=True,
        code_hedging_retried=True, premature_failure_retried=True,
    )
    with pytest.raises(SavedError):
        if ending == "suspend":
            await runner._suspend_turn(st, RuntimeError("capacity"))
        elif ending == "cap":
            await runner._finalize_cap_hit(st)
        elif ending == "error":
            await runner._llm_error_done(st, RuntimeError("error"))
        else:
            await runner._finalize_or_retry(st, SimpleNamespace(text="Done.", stop_reason=ending))
    assert [s["content"] for s in sender.sends] == ["started"]


async def test_ordinary_finish_waits_only_for_the_started_commit():
    _hub, segment, sender, _s, _inbox = _segment()
    sender.hold = asyncio.Event()
    _offer(segment, "Update: started")
    await sender.entered.wait()
    _offer(segment, "Update: still queued")
    finishing = asyncio.create_task(segment.finish(wait_for_started_send=True, reason="end"))
    await asyncio.sleep(0)
    assert not finishing.done()
    sender.hold.set()
    await finishing
    assert [s["content"] for s in sender.sends] == ["started"]
    assert segment.stats["dropped_closed_end"] == 1


async def test_close_before_the_commit_accounts_for_the_unsent_handoff(caplog):
    _hub, segment, sender, _s, _inbox = _segment()
    _offer(segment, "Update: unsent")
    await asyncio.sleep(0)
    assert segment._send is not None and not sender.entered.is_set()
    with caplog.at_level(logging.INFO, logger="odin.discord"):
        await segment.finish(wait_for_started_send=False, reason="interrupted")
        await _drain(segment)
    assert not sender.sends
    lines = [r.getMessage() for r in caplog.records if "Live updates" in r.getMessage()]
    assert len(lines) == 1
    assert "dropped_before_send=1" in lines[0] and "outstanding=0" in lines[0]


async def test_interrupted_finish_does_not_wait_and_never_cancels_the_commit(caplog):
    _hub, segment, sender, _s, _inbox = _segment()
    sender.hold = asyncio.Event()
    body = "Checking the late-settlement sample."
    _offer(segment, f"Update: {body}")
    await sender.entered.wait()
    with caplog.at_level(logging.INFO, logger="odin.discord"):
        await segment.finish(wait_for_started_send=False, reason="interrupted")
        assert not segment._send.done()
        sender.hold.set()
        await asyncio.wait({segment._send})
        await asyncio.sleep(0)
    assert [s["content"] for s in sender.sends] == [body]
    messages = [r.getMessage() for r in caplog.records]
    assert any("settled late: confirmed=1" in m for m in messages)
    # Odin 4.35.2 (#843 review): logs carry counts only, neither the label nor the posted note body.
    assert "Update:" not in caplog.text
    assert body not in caplog.text


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (PermissionError("Delivery requires an admitted request context"), "rejected"),
        (RuntimeError("store unavailable"), "unknown"),
        (OSError("disk"), "unknown"),
    ],
)
async def test_commit_outcomes(error, outcome):
    _hub, segment, sender, _s, _inbox = _segment()
    sender.fail = error
    _offer(segment, "Update: one")
    await _drain(segment)
    assert sender.sends == [] and segment.stats[outcome] == 1


# -- the engine fence and same-conversation order -------------------------------


def test_no_segment_without_a_sender_or_after_engine_close():
    hub = lu.LiveUpdateHub()
    assert hub.current_generation() is None
    assert hub.open_segment(channel=CHANNEL, generation=1, live=Setting(), turn_id="t") is None
    hub.bind_sender(Sender())
    assert hub.current_generation() == lu.ENGINE_GENERATION
    assert hub.open_segment(channel=CHANNEL, generation=2, live=Setting(), turn_id="t") is None
    hub.close_permanently()
    assert hub.current_generation() is None
    assert hub.open_segment(channel=CHANNEL, generation=1, live=Setting(), turn_id="t") is None


async def test_engine_close_drops_admission_and_waits_briefly_for_a_started_commit():
    hub, segment, sender, _s, _inbox = _segment()
    sender.hold = asyncio.Event()
    _offer(segment, "Update: started before close")
    await sender.entered.wait()
    hub.close_permanently()
    _offer(segment, "Update: during close")
    await asyncio.sleep(0)
    assert segment.stats["dropped_engine_closed"] == 1
    # A commit that does not finish in time is left to the loop, never cancelled.
    await hub.drain_sends(timeout=0.01)
    assert not segment._send.done()
    sender.hold.set()
    await hub.drain_sends(timeout=1.0)
    assert [s["content"] for s in sender.sends] == ["started before close"]


async def test_a_later_segment_waits_for_an_earlier_segments_commit():
    hub, first, sender, setting, _inbox = _segment()
    sender.hold = asyncio.Event()
    _offer(first, "Update: from the first segment")
    await sender.entered.wait()
    second = hub.open_segment(
        channel=CHANNEL, generation=hub.current_generation(), live=setting, turn_id="t1"
    )
    second.bind(lambda: ChatTurnInbox(), asyncio.Event())
    _offer(second, "Update: from the resumed segment")
    await _drain(second)
    assert second.stats["dropped_earlier_segment"] == 1
    sender.hold.set()
    await _drain(first)
    _offer(second, "Update: after it settled")
    await _drain(second)
    assert [s["content"] for s in sender.sends] == [
        "from the first segment",
        "after it settled",
    ]
