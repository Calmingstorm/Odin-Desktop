"""Desktop 1.11.0, through the real core and IPC: Stop while a request's audio is being prepared,
the position an attachment's audio carries, picked WebM audio, and audio receipts across a
suspension and both resume paths.

Listening is a deterministic stand-in for src.audio.evidence with the real receipt identity (its
sha256 and fingerprint), so a checkpoint's audio restores as real audio does, without FFmpeg.
The serving provider is a stub that marks the audio it is given as delivered, as Codex does.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from src import audio
from src.audio import checkpoint
from src.audio.prepare import Prepared
from src.desktop import audio_intake
from src.desktop.core import CoreService
from src.llm.errors import LLMCapacityError
from src.llm.recovery import RecoveryPolicy
from src.llm.types import LLMResponse
from tests.test_desktop_attachment_knowledge import upload
from tests.test_desktop_auto_resume import recover_capacity, wait_until
from tests.test_desktop_core_durability import Provider, config
from tests.test_desktop_core_lifecycle import connect, profile, request
from tests.test_desktop_request_core import settled

WEBM = b"\x1aE\xdf\xa3 stand-in recorder webm"
# These test routing with stand-in audio, not the host's sandboxed worker (as Odin's routing tests):
# resuming restores audio only while the worker's check passes.
pytestmark = pytest.mark.usefixtures("audio_worker_available")


class Listening:
    """src.audio.evidence's stand-in, with the identity real evidence carries."""

    def __init__(self):
        self.calls, self.cancelled = [], 0
        self.hold: tuple[asyncio.Event, asyncio.Event] | None = None
        self.refuse: set[str] = set()

    async def __call__(self, data, *, filename="", media_type="", voice=False, owner="",
                       question="", start_s=0.0, end_s=None, track=None, sample_rate_hz=None,
                       extract_audio=False, clip="", **_rest):
        self.calls.append({"filename": filename, "media_type": media_type, "voice": voice})
        if self.hold is not None:
            entered, release = self.hold
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if filename in self.refuse:
            raise ValueError("Audio is unsupported, damaged, encrypted, or exceeded worker limits.")
        end = 1.5 if end_s is None else end_s
        # A long recording: its first part only, deferred (as Odin's listener cuts one).
        long = filename.startswith("long")
        total, deferred = (4.0 if long else 1.5), long and end_s is None
        part = Prepared(data, "audio/webm", start_s, end, total, "unchanged", deferred=deferred)
        digest = hashlib.sha256(data).hexdigest()
        identity = (digest, part.start_s, part.end_s, track, sample_rate_hz, question, voice)
        rest = f"; deferred to {total}s, continue with start_s={end} and sha256" if deferred else ""
        return audio.AudioEvidence(
            part, f"[Audio: {filename}; prepared {start_s}–{end}s of {total}s; unchanged; "
                  f"sha256={digest}{rest}]", question, voice, owner,
            fingerprint=hashlib.sha256(repr(identity).encode()).hexdigest(), sha256=digest,
            clip=clip, extract_audio=extract_audio)


class Serving:
    """The stub provider's turn: records the audio and text it is given, marks the audio
    delivered, and can be out of capacity until recovered."""

    def __init__(self, provider):
        self.provider, self.audio, self.texts, self.outage = provider, [], [], False
        # "unconfirmed": the send's outcome is unknown, as the transport leaves a timed-out send;
        # "defer": the first audio waits for a later request, as the listener defers one.
        self.mode = "deliver"
        provider.chat_with_tools = self.respond

    async def respond(self, **kwargs):
        self.provider.calls += 1
        heard = []
        for message in kwargs["messages"]:
            content = message["content"]
            for block in ([{"type": "text", "text": content}] if isinstance(content, str)
                          else content):
                if block.get("type") == "audio":
                    heard.append(block["audio"])
                elif block.get("type") == "text":
                    self.texts.append(block["text"])
        self.audio.append(heard)
        if self.mode == "unconfirmed":
            for item in heard:
                item.in_flight = True
        if self.outage:
            raise LLMCapacityError("Temporary test capacity", provider="codex", model="test")
        for position, item in enumerate(heard):
            if self.mode == "unconfirmed":
                continue
            if self.mode == "defer" and position == 0:
                item.observation = "[Audio deferred: over this request's audio budget]"
                continue
            item.deliver(native=True)
        return LLMResponse(text="Received the request.")


async def run(tmp_path, monkeypatch, steps, *, auto_resume=False):
    async def available(_client=None):
        return True

    listening = Listening()
    monkeypatch.setattr(audio, "enabled_async", available)
    monkeypatch.setattr(audio, "evidence", listening)
    monkeypatch.setattr(checkpoint, "evidence", listening)
    if auto_resume:
        monkeypatch.setattr("src.discord.turn_resume._AUTO_POLL_SECONDS", 0.03)
    provider = Provider()
    serving = Serving(provider)
    paths, socket_path, token_file = profile(tmp_path)
    cfg = config(paths)
    cfg.turn_state.auto_resume = auto_resume
    core = CoreService(paths, socket_path, token_file, config_provider=lambda _: cfg,
                       runtime_provider=lambda *_: SimpleNamespace(codex_client=provider))
    read_fd, write_fd = os.pipe()
    writer = None
    try:
        await core.start(read_fd)
        core.engine.deps.llm_gateway._recovery_policy_source = lambda: RecoveryPolicy(
            deadline_seconds=0.05, backoff_base=0.001, backoff_cap=0.002, retry_after_cap=0.005)
        reader, writer, _ = await connect(socket_path)
        created = await request(reader, writer, "conversations.create", {})
        cid = created["result"]["conversation"]["id"]
        context = SimpleNamespace(core=core, provider=provider, serving=serving,
                                  listening=listening, reader=reader, writer=writer, cid=cid,
                                  paths=paths)
        return await steps(context)
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await core.close()
        os.close(read_fd)
        os.close(write_fd)


async def send(ctx, key, text, attachments):
    sent = await request(ctx.reader, ctx.writer, "submission.send", {
        "client_submission_id": key, "conversation_id": ctx.cid, "text": text,
        "attachments": attachments})
    assert sent["ok"], sent
    return sent["result"]["request_id"]


async def attach(ctx, name, data=WEBM, mime="audio/webm", voice=False):
    ref = await upload(ctx.reader, ctx.writer, ctx.cid, name, data, mime=mime)
    return {"ref": ref, "add_to_knowledge": False, **({"voice_note": True} if voice else {})}


def receipts(core, request_id):
    return [[(item["index"], item["status"]) for item in frame["payload"]["receipts"]]
            for frame in core.events.between(0)
            if frame["type"] == "request.audio_receipts"
            and frame["payload"]["request_id"] == request_id]


def published(core, request_id):
    return [frame["payload"]["receipts"] for frame in core.events.between(0)
            if frame["type"] == "request.audio_receipts"
            and frame["payload"]["request_id"] == request_id]


def state(core, request_id):
    return core.requests.get_request(request_id)["state"]


def clip_positions(paths):
    with sqlite3.connect(paths.data_dir / "audio-uploads" / "clips.sqlite3") as db:
        return [row[0] for row in db.execute("SELECT attachment_index FROM clips ORDER BY rowid")]


async def replies(ctx):
    snapshot = await request(ctx.reader, ctx.writer, "conversation.snapshot",
                             {"conversation_id": ctx.cid})
    return [item["text"] for item in snapshot["result"]["messages"]["items"]
            if item["role"] == "assistant"]


async def test_stop_while_audio_is_prepared_ends_the_request_before_any_provider_call(
        tmp_path, monkeypatch):
    async def steps(ctx):
        entered, release = asyncio.Event(), asyncio.Event()
        ctx.listening.hold = (entered, release)
        stopped = await send(ctx, "voice", "", [await attach(ctx, "Voice note.webm", voice=True)])
        following = await send(ctx, "later", "And this, after it.", [])
        await asyncio.wait_for(entered.wait(), 5)
        assert state(ctx.core, stopped) == "running"
        stop = await request(ctx.reader, ctx.writer, "control.stop", {
            "control_command_id": "stop-1", "conversation_id": ctx.cid,
            "request_id": stopped, "generation": 1})
        assert stop["result"] == {"disposition": "requested"}
        # The stop ends the preparation itself: the worker is cancelled, never released.
        await settled(ctx.core)
        assert ctx.listening.cancelled == 1
        assert state(ctx.core, stopped) == "cancelled"
        assert receipts(ctx.core, stopped) == []
        # The voice note never reached the provider; the request queued behind it still ran.
        assert state(ctx.core, following) == "completed"
        assert ctx.serving.audio == [[]] and ctx.provider.calls == 1
        assert any("And this, after it." in text for text in ctx.serving.texts)
        assert (await replies(ctx))[0].startswith("Task stopped by user.")
        confirmed = ctx.core.store.connection.execute(
            "SELECT disposition FROM desktop_controls WHERE control_command_id='stop-1'"
        ).fetchone()[0]
        assert confirmed == "confirmed"
        # Nothing of the stopped request still owns the conversation's cancellation.
        assert ctx.core.engine.deps.channel_state.active_requests.get(ctx.cid) is None
    await run(tmp_path, monkeypatch, steps)


@pytest.mark.parametrize("stopped", [True, False])
async def test_a_stopped_request_runs_no_model_backed_history_work(tmp_path, monkeypatch, stopped):
    # A conversation long enough to compact: stopped while its audio is prepared, the request
    # reaches neither provider entry point (no compaction, no turn). Not stopped, the same history
    # does compact, so the case cannot pass for want of history.
    async def steps(ctx):
        # Through the transcript, as Desktop seeds a conversation's model context from it.
        for index in range(130):
            ctx.core.requests.transcript.commit(
                ctx.cid, "user" if index % 2 == 0 else "assistant",
                f"An earlier message, number {index}.")
        summaries = []

        async def chat(*args, **kwargs):
            summaries.append(kwargs.get("system") or args)
            return "- Earlier messages: ordinary conversation."

        ctx.provider.chat = chat
        entered, release = asyncio.Event(), asyncio.Event()
        if stopped:
            ctx.listening.hold = (entered, release)
        rid = await send(ctx, "long", "Listen.", [await attach(ctx, "Voice note.webm", voice=True)])
        if stopped:
            await asyncio.wait_for(entered.wait(), 5)
            stop = await request(ctx.reader, ctx.writer, "control.stop", {
                "control_command_id": "stop-long", "conversation_id": ctx.cid,
                "request_id": rid, "generation": 1})
            assert stop["result"] == {"disposition": "requested"}
        await settled(ctx.core)
        if stopped:
            assert (summaries, ctx.provider.calls) == ([], 0)
            assert state(ctx.core, rid) == "cancelled"
            confirmed = ctx.core.store.connection.execute(
                "SELECT disposition FROM desktop_controls WHERE control_command_id='stop-long'"
            ).fetchone()[0]
            assert confirmed == "confirmed"
        else:
            assert summaries and ctx.provider.calls == 1
            assert state(ctx.core, rid) == "completed"
    await run(tmp_path, monkeypatch, steps)


async def test_with_turn_durability_off_a_stopped_request_is_cancelled_not_completed(
        tmp_path, monkeypatch):
    async def steps(ctx):
        ctx.core.engine.deps.turn_store = None  # as a profile with turn durability off
        entered, release = asyncio.Event(), asyncio.Event()
        ctx.listening.hold = (entered, release)
        rid = await send(ctx, "voice", "", [await attach(ctx, "Voice note.webm", voice=True)])
        await asyncio.wait_for(entered.wait(), 5)
        await request(ctx.reader, ctx.writer, "control.stop", {
            "control_command_id": "stop-1", "conversation_id": ctx.cid, "request_id": rid,
            "generation": 1})
        await settled(ctx.core)
        assert state(ctx.core, rid) == "cancelled" and ctx.provider.calls == 0
        assert not ctx.core.requests._turn_handles
    await run(tmp_path, monkeypatch, steps)


async def test_a_stop_given_once_the_audio_is_prepared_survives_the_runner_binding_it_again(
        tmp_path, monkeypatch):
    # The stop lands after the preparation but before the turn starts: the runner's own binding
    # of the same request keeps it, so the turn ends before any provider call, confirmed.
    async def steps(ctx):
        prepare, waiters = ctx.core.requests._prepare_attachments, []

        async def then_stop(message):
            prepared = await prepare(message)
            waiters.append(ctx.core.engine.deps.channel_state.request_stop(ctx.cid))
            return prepared

        monkeypatch.setattr(ctx.core.requests, "_prepare_attachments", then_stop)
        rid = await send(ctx, "voice", "", [await attach(ctx, "Voice note.webm", voice=True)])
        await settled(ctx.core)
        ((owner, waiter),) = waiters
        assert owner == rid and waiter.done() and waiter.result().confirmed
        assert state(ctx.core, rid) == "cancelled" and ctx.provider.calls == 0
        # Prepared but never sent: it settles as not heard.
        assert ctx.listening.cancelled == 0
        assert receipts(ctx.core, rid) == [[(0, "unavailable")]]
    await run(tmp_path, monkeypatch, steps)


async def test_a_new_request_never_inherits_an_ended_requests_stop():
    from src.desktop.services import DesktopChannelState

    registry = DesktopChannelState()
    first = registry.set_active_request("c1", "r1", asyncio.Event())
    first.set()
    assert registry.set_active_request("c1", "r1", asyncio.Event()).is_set()
    assert not registry.set_active_request("c1", "r2", asyncio.Event()).is_set()
    registry.clear_active_request("c1", "r2")
    assert not registry.set_active_request("c1", "r2", asyncio.Event()).is_set()


async def test_each_audio_attachment_keeps_its_place_in_the_message(tmp_path, monkeypatch):
    async def steps(ctx):
        note = await attach(ctx, "notes.txt", b"plain text", "text/plain")
        voice = await attach(ctx, "Voice note.webm", voice=True)
        song = await attach(ctx, "song.webm")
        rid = await send(ctx, "mixed", "", [note, voice, song])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "completed"
        (heard,) = ctx.serving.audio
        assert [item.voice for item in heard] == [True, False]
        assert ["item=1;" in item.receipt for item in heard] == [True, False]
        assert ["item=2;" in item.receipt for item in heard] == [False, True]
        assert clip_positions(ctx.paths) == [1, 2]
        assert receipts(ctx.core, rid) == [[(1, "sent"), (2, "sent")]]
    await run(tmp_path, monkeypatch, steps)


async def test_a_picked_webm_holding_only_audio_is_heard_and_a_video_stays_a_video(
        tmp_path, monkeypatch):
    probed = []

    def decide(data, stop):
        probed.append(data)
        return data == WEBM

    monkeypatch.setattr(audio_intake, "_audio_only", decide)

    async def steps(ctx):
        picked = await attach(ctx, "take.webm", mime="application/octet-stream")
        movie = await attach(ctx, "movie.webm", b"\x1aE\xdf\xa3 a video",
                             "application/octet-stream")
        rid = await send(ctx, "picked", "", [picked, movie])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "completed"
        assert probed == [WEBM, b"\x1aE\xdf\xa3 a video"]
        # Heard as audio, under the type its streams show; the video is kept to listen to later.
        assert [call["media_type"] for call in ctx.listening.calls] == ["audio/webm"]
        (heard,) = ctx.serving.audio
        assert len(heard) == 1 and "item=0;" in heard[0].receipt
        assert any("[Video: movie.webm" in text for text in ctx.serving.texts)
        assert receipts(ctx.core, rid) == [[(0, "sent")]]
    await run(tmp_path, monkeypatch, steps)


@pytest.mark.parametrize("path", ["manual", "automatic", "manual_after_restart"])
async def test_receipts_wait_out_a_suspension_and_follow_what_the_resume_delivered(
        tmp_path, monkeypatch, path):
    async def steps(ctx):
        ctx.listening.refuse = {"broken.webm"}
        ctx.serving.outage = True
        broken = await attach(ctx, "broken.webm")
        song = await attach(ctx, "song.webm")
        rid = await send(ctx, "suspended", "Listen to these.", [broken, song])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "suspended"
        # Not heard yet, nor known not to be: nothing is shown while the request waits.
        assert receipts(ctx.core, rid) == []
        if path == "manual_after_restart":
            ctx.core.requests._held_receipts.clear()  # as a core started again would hold
        ctx.serving.outage = False
        recover_capacity(ctx.core)
        if path == "automatic":
            await wait_until(lambda: state(ctx.core, rid) == "completed")
        else:
            resumed = await request(ctx.reader, ctx.writer, "control.resume", {
                "control_command_id": "resume-1", "conversation_id": ctx.cid,
                "request_id": rid, "generation": 1})
            assert resumed["result"] == {"disposition": "admitted"}, resumed
        await settled(ctx.core)
        assert state(ctx.core, rid) == "completed"
        assert [item.delivered for item in ctx.serving.audio[-1]] == [True]
        (final,) = published(ctx.core, rid)
        if path == "manual_after_restart":
            # Rebuilt from the restored audio: the one that was prepared, now heard.
            assert [(r["index"], r["status"], r["filename"]) for r in final] == [
                (1, "sent", "song.webm")]
        else:
            # The receipts held at the suspension, with the resumed delivery: the one that
            # could not be prepared keeps its reason.
            assert [(r["index"], r["status"]) for r in final] == [(0, "unavailable"), (1, "sent")]
            assert "damaged" in final[0]["reason"] and "reason" not in final[1]
            assert final[1]["filename"] == "song.webm"
        assert ctx.core.requests._held_receipts == {}
    await run(tmp_path, monkeypatch, steps, auto_resume=path == "automatic")


async def test_a_request_that_ends_without_resuming_shows_its_audio_was_not_heard(tmp_path,
                                                                                  monkeypatch):
    async def steps(ctx):
        ctx.serving.outage = True
        rid = await send(ctx, "suspended", "Listen.", [await attach(ctx, "song.webm")])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "suspended" and receipts(ctx.core, rid) == []
        # A later generation that fails without delivering settles them as not heard.
        ctx.serving.outage = False
        recover_capacity(ctx.core)

        async def refuse(**_kwargs):
            raise RuntimeError("Harmless stub failure")

        ctx.provider.chat_with_tools = refuse
        await request(ctx.reader, ctx.writer, "control.resume", {
            "control_command_id": "resume-1", "conversation_id": ctx.cid,
            "request_id": rid, "generation": 1})
        await settled(ctx.core)
        assert state(ctx.core, rid) == "failed"
        assert receipts(ctx.core, rid) == [[(0, "unavailable")]]
    await run(tmp_path, monkeypatch, steps)


async def test_a_preparation_that_fails_fails_its_request_with_a_notice(tmp_path, monkeypatch):
    async def steps(ctx):
        async def broken(message):
            raise RuntimeError("Harmless stub failure")

        monkeypatch.setattr(ctx.core.requests, "_prepare_attachments", broken)
        rid = await send(ctx, "broken", "", [await attach(ctx, "song.webm")])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "failed" and ctx.provider.calls == 0
        snapshot = await request(ctx.reader, ctx.writer, "conversation.snapshot",
                                 {"conversation_id": ctx.cid})
        notices = [item["text"] for item in snapshot["result"]["messages"]["items"]
                   if item["role"] == "notice"]
        assert notices and "Harmless stub failure" in notices[-1]
        # Its binding went with it: the next request is not taken for it.
        assert ctx.core.engine.deps.channel_state.active_requests.get(ctx.cid) is None
    await run(tmp_path, monkeypatch, steps)


async def test_receipts_that_cannot_be_settled_never_change_the_request(tmp_path, monkeypatch):
    async def steps(ctx):
        def unavailable(*_args):
            raise RuntimeError("Harmless stub failure")

        monkeypatch.setattr(ctx.core.requests, "_settle_audio_receipts", unavailable)
        rid = await send(ctx, "song", "", [await attach(ctx, "song.webm")])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "completed" and receipts(ctx.core, rid) == []
    await run(tmp_path, monkeypatch, steps)


def evidence(key, *, receipt="[Audio: a]", delivered=False, deferred=False):
    part = Prepared(b"", "audio/webm", 0.0, 1.5, 4.0 if deferred else 1.5, "unchanged",
                    deferred=deferred)
    return audio.AudioEvidence(part, receipt, key=key, delivered=delivered)


async def test_held_receipts_are_bounded_and_a_delivered_deferred_part_says_where_it_continues(
        tmp_path, monkeypatch):
    from src.desktop import requests as requests_module
    from src.discord.attachments import AudioAttachmentReceipt

    async def steps(ctx):
        service = ctx.core.requests
        monkeypatch.setattr(requests_module, "_HELD_RECEIPTS", 1)

        def message(rid):
            return SimpleNamespace(request_id=rid, conversation_id=ctx.cid, message_id="m-" + rid)

        long = evidence("k-long", deferred=True)
        service._settle_audio_receipts(
            message("r1"), [AudioAttachmentReceipt(0, "long.webm", item=long)], None, "suspended")
        assert list(service._held_receipts) == ["r1"]
        service._settle_audio_receipts(
            message("r2"), [AudioAttachmentReceipt(0, "other.webm", error="damaged")], None,
            "suspended")
        assert list(service._held_receipts) == ["r2"]  # the oldest held went first
        service._held_receipts["r1"] = [({"index": 0, "filename": "long.webm",
                                          "status": "unavailable"}, "k-long", 1.5)]
        long.delivered = True
        turn = SimpleNamespace(messages=[{"role": "user", "content": [
            {"type": "audio", "audio": long}, {"type": "text", "text": "listen"}]}])
        service._settle_audio_receipts(message("r1"), [], turn, "completed")
        (final,) = published(ctx.core, "r1")
        assert final == [{"index": 0, "filename": "long.webm", "status": "sent",
                          "deferred_start_s": 1.5}]
    await run(tmp_path, monkeypatch, steps)


def test_receipts_rebuilt_after_a_restart_take_only_this_messages_own_audio():
    from src.desktop.requests import RequestService

    message = SimpleNamespace(message_id="m_1", attachments=(
        {"name": "notes.txt"}, {"name": "song.webm"}))
    # A part restored to exactly its original range is not deferred itself: where listening
    # continues comes from the original receipt, never from a fractional end.
    own = evidence("k-own", receipt=(
        "[Audio: song.webm; prepared 0.0–1.5s of 4.0s; unchanged; sha256=ab; deferred to 4.0s, "
        "continue with start_s=1.5 and sha256; author=o; message=m_1; item=1; clip=c]"),
        delivered=True)
    restored = {
        "k-own": own,
        # Another message's audio, and a clip a tool listened to: neither is this message's.
        "k-other": evidence("k-other", receipt="[Audio: x; author=o; message=m_2; item=0; clip=d]"),
        "k-tool": evidence("k-tool", receipt="[Audio: clip; prepared 0.0–1.5s of 1.5s]"),
    }
    rebuilt = RequestService._restored_receipts(message, restored)
    assert [(item["index"], item["filename"], item["status"], key, next_start)
            for item, key, next_start in rebuilt] == [(1, "song.webm", "sent", "k-own", 1.5)]
    covered = evidence("k-frame", receipt=(
        "[Audio: song.webm; prepared 0.0–1.49s of 1.5s; unchanged; sha256=ab; covered to 1.5s "
        "within one frame; author=o; message=m_1; item=1; clip=c]"), delivered=True)
    ((item, _key, next_start),) = RequestService._restored_receipts(message, {"k": covered})
    assert next_start is None and item["status"] == "sent"


async def test_a_send_whose_delivery_is_unknown_says_so_and_is_never_sent_again(tmp_path,
                                                                                 monkeypatch):
    async def steps(ctx):
        ctx.serving.mode = "unconfirmed"
        fresh = await send(ctx, "fresh", "", [await attach(ctx, "song.webm")])
        await settled(ctx.core)
        assert receipts(ctx.core, fresh) == [[(0, "unknown")]]
        # Held through a suspension: the resumed request is told delivery is unknown and gets no
        # audio again; its receipt still says unknown, never "not heard".
        ctx.serving.outage = True
        held = await send(ctx, "held", "Listen.", [await attach(ctx, "again.webm")])
        await settled(ctx.core)
        assert state(ctx.core, held) == "suspended" and receipts(ctx.core, held) == []
        ctx.serving.outage, ctx.serving.mode = False, "deliver"
        recover_capacity(ctx.core)
        resumed = await request(ctx.reader, ctx.writer, "control.resume", {
            "control_command_id": "resume-1", "conversation_id": ctx.cid, "request_id": held,
            "generation": 1})
        assert resumed["result"] == {"disposition": "admitted"}
        await settled(ctx.core)
        assert state(ctx.core, held) == "completed" and ctx.serving.audio[-1] == []
        assert any("prior audio delivery is unknown" in text for text in ctx.serving.texts)
        assert receipts(ctx.core, held) == [[(0, "unknown")]]
    await run(tmp_path, monkeypatch, steps)


async def test_a_piece_the_resumed_request_defers_is_kept_to_listen_to_later(tmp_path,
                                                                              monkeypatch):
    async def steps(ctx):
        ctx.serving.outage = True
        rid = await send(ctx, "deferred", "Listen.",
                         [await attach(ctx, "first.webm"), await attach(ctx, "second.webm")])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "suspended"
        ctx.serving.outage, ctx.serving.mode = False, "defer"
        recover_capacity(ctx.core)
        await request(ctx.reader, ctx.writer, "control.resume", {
            "control_command_id": "resume-1", "conversation_id": ctx.cid, "request_id": rid,
            "generation": 1})
        await settled(ctx.core)
        assert receipts(ctx.core, rid) == [[(0, "deferred"), (1, "sent")]]
    await run(tmp_path, monkeypatch, steps)


@pytest.mark.parametrize("restart", [False, True])
async def test_where_listening_continues_survives_a_resume(tmp_path, monkeypatch, restart):
    async def steps(ctx):
        ctx.serving.outage = True
        rid = await send(ctx, "long", "Listen.", [await attach(ctx, "long.webm")])
        await settled(ctx.core)
        if restart:
            ctx.core.requests._held_receipts.clear()  # as a core started again would hold
        ctx.serving.outage = False
        recover_capacity(ctx.core)
        await request(ctx.reader, ctx.writer, "control.resume", {
            "control_command_id": "resume-1", "conversation_id": ctx.cid, "request_id": rid,
            "generation": 1})
        await settled(ctx.core)
        # The restored part is exactly its first range (not deferred itself); the original
        # receipt still says where listening continues.
        assert [item.prepared.deferred for item in ctx.serving.audio[-1]] == [False]
        (final,) = published(ctx.core, rid)
        assert [(r["status"], r.get("deferred_start_s")) for r in final] == [("sent", 1.5)]
    await run(tmp_path, monkeypatch, steps)


async def test_a_resume_word_takes_a_voice_note_only_as_a_new_message(tmp_path, monkeypatch):
    async def steps(ctx):
        # No preserved work: "continue" with a note is an ordinary message.
        rid = await send(ctx, "plain", "continue",
                         [await attach(ctx, "Voice note.webm", voice=True)])
        await settled(ctx.core)
        assert state(ctx.core, rid) == "completed" and receipts(ctx.core, rid) == [[(0, "sent")]]
        # Preserved work: the bare word with a note is refused (core tests); other words with it
        # are a new request that hears the note, and the preserved work waits.
        ctx.serving.outage = True
        held = await send(ctx, "held", "Listen.", [])
        await settled(ctx.core)
        assert state(ctx.core, held) == "suspended"
        ctx.serving.outage = False
        recover_capacity(ctx.core)
        fresh = await send(ctx, "words", "continue please",
                           [await attach(ctx, "Voice note 2.webm", voice=True)])
        await settled(ctx.core)
        assert fresh != held and receipts(ctx.core, fresh) == [[(0, "sent")]]
        assert state(ctx.core, held) == "suspended"
    await run(tmp_path, monkeypatch, steps)


async def test_deleting_a_conversation_removes_its_clips_and_workspace_and_no_other(
        tmp_path, monkeypatch):
    async def steps(ctx):
        from src.discord.attachments import AttachmentProcessor

        cfg = ctx.core.engine.deps.get_config().attachments
        root = AttachmentProcessor(temp_dir=cfg.temp_directory).temp_dir
        other = (await request(ctx.reader, ctx.writer, "conversations.create", {}))[
            "result"]["conversation"]["id"]
        mine = await send(ctx, "mine", "", [await attach(ctx, "Voice note.webm", voice=True)])
        await settled(ctx.core)
        ctx.cid, kept_cid = other, ctx.cid
        kept = await send(ctx, "kept", "", [await attach(ctx, "song.webm")])
        await settled(ctx.core)
        ctx.cid = kept_cid

        def clips():
            with sqlite3.connect(ctx.paths.data_dir / "audio-uploads" / "clips.sqlite3") as db:
                return sorted(row[0] for row in db.execute("SELECT message_id FROM clips"))

        def message_of(rid):
            return ctx.core.requests.get_request(rid)["message_id"]

        assert clips() == sorted([message_of(mine), message_of(kept)])
        assert (root / ctx.cid).is_dir() and (root / other).is_dir()
        conversation = ctx.core.conversations.get(ctx.cid)
        deleted = await request(ctx.reader, ctx.writer, "conversations.delete",
                                {"id": ctx.cid, "expected_rev": conversation["rev"]})
        assert deleted["ok"], deleted
        assert clips() == [message_of(kept)]
        assert not (root / ctx.cid).exists() and (root / other).is_dir()
        # A conversation that never kept a file deletes cleanly too.
        empty = (await request(ctx.reader, ctx.writer, "conversations.create", {}))[
            "result"]["conversation"]
        assert (await request(ctx.reader, ctx.writer, "conversations.delete",
                              {"id": empty["id"], "expected_rev": empty["rev"]}))["ok"]
    await run(tmp_path, monkeypatch, steps)


def clip_messages(paths):
    with sqlite3.connect(paths.data_dir / "audio-uploads" / "clips.sqlite3") as db:
        return sorted(row[0] for row in db.execute("SELECT message_id FROM clips"))


@pytest.mark.parametrize("kind", ["voice note", "video"])
async def test_a_stopped_request_settles_only_once_its_clip_is_written_so_delete_removes_it(
        tmp_path, monkeypatch, kind):
    from src.audio import store
    from src.discord.attachments import AttachmentProcessor

    entered, release = threading.Event(), threading.Event()
    real = store.store_clip

    def held(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(store, "store_clip", held)
    monkeypatch.setattr(audio_intake, "_audio_only", lambda data, stop: False)

    async def steps(ctx):
        cfg = ctx.core.engine.deps.get_config().attachments
        workspace = AttachmentProcessor(temp_dir=cfg.temp_directory).temp_dir / ctx.cid
        video = b"\x1aE\xdf\xa3 a video"
        item = (await attach(ctx, "Voice note.webm", voice=True) if kind == "voice note" else
                await attach(ctx, "movie.webm", video, "application/octet-stream"))
        rid = await send(ctx, "held", "", [item])
        assert await asyncio.to_thread(entered.wait, 5)
        stop = await request(ctx.reader, ctx.writer, "control.stop", {
            "control_command_id": "stop-1", "conversation_id": ctx.cid,
            "request_id": rid, "generation": 1})
        assert stop["result"] == {"disposition": "requested"}
        # The write still under way holds the request, so its conversation can't go under it.
        await asyncio.sleep(0.3)
        assert state(ctx.core, rid) == "stop_requested"
        rev = ctx.core.conversations.get(ctx.cid)["rev"]
        busy = await request(ctx.reader, ctx.writer, "conversations.delete",
                             {"id": ctx.cid, "expected_rev": rev})
        assert busy["error"]["code"] == "busy"
        release.set()  # the write ends on its own, not on any Delete
        await settled(ctx.core)
        assert state(ctx.core, rid) == "cancelled" and ctx.provider.calls == 0
        message = ctx.core.requests.get_request(rid)["message_id"]
        assert clip_messages(ctx.paths) == [message]
        rev = ctx.core.conversations.get(ctx.cid)["rev"]
        deleted = await request(ctx.reader, ctx.writer, "conversations.delete",
                                {"id": ctx.cid, "expected_rev": rev})
        assert deleted["ok"], deleted
        assert clip_messages(ctx.paths) == [] and not workspace.exists()
    try:
        await run(tmp_path, monkeypatch, steps)
    finally:
        release.set()


async def test_a_cancelled_clip_write_is_waited_out_when_cancelled_again_or_failing(monkeypatch):
    from src.audio import store

    started, release = threading.Event(), threading.Event()
    finished = []

    def slow(data, *, fail=False):
        started.set()
        assert release.wait(5)
        finished.append(fail)
        if fail:
            raise sqlite3.OperationalError("database is locked")
        return "clip-1"

    monkeypatch.setattr(store, "store_clip", slow)
    for fail in (False, True):
        started.clear()
        release.clear()
        task = asyncio.create_task(store.store_clip_settled(b"x", fail=fail))
        assert await asyncio.to_thread(started.wait, 5)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0.05)
            assert not task.done()
        release.set()
        # The cancellation goes on once the write has ended, whatever it ended in.
        with pytest.raises(asyncio.CancelledError):
            await task
    assert finished == [False, True]
    assert await store.store_clip_settled(b"x") == "clip-1"


def restored_text_only(*, in_flight, receipt):
    """A piece restored from a checkpoint as text only (its listener answered or failed), with
    the record exactly as the checkpoint codec packs it."""
    from src.audio import checkpoint

    part = Prepared(b"", "audio/wav", 0.0, 1199.0, 1201.0, "unchanged", deferred=True)
    item = audio.AudioEvidence(part, receipt, "", False, "owner", key="k1", fingerprint="a" * 64,
                               sha256="b" * 64)
    item.observation = "[Audio unavailable: the listener did not answer]"
    item.in_flight = in_flight
    record = checkpoint._pack(item, owner="owner", scope=checkpoint._scope_digest("credential"))
    restored, gap = asyncio.run(checkpoint._restore(
        record, owner="owner", channel="c1", credential="credential", allowed=lambda: True,
        tool_origin=False))
    assert gap == ""
    return restored


@pytest.mark.parametrize("in_flight,status", [(True, "unknown"), (False, "unavailable")])
def test_a_text_only_restore_keeps_whether_its_send_was_unconfirmed(in_flight, status):
    from src.desktop.requests import RequestService

    receipt = ("[Audio: long.wav; prepared 0.0–1199.0s of 1201.0s; unchanged; sha256=" + "b" * 64
               + "; deferred to 1201.0s, continue with start_s=1199.0 and sha256; author=o; "
               "message=m_1; item=0; clip=c]")
    restored = restored_text_only(in_flight=in_flight, receipt=receipt)
    # A timed-out listen and a rejected one restore with the same text; only the flight state
    # tells them apart, and it survives the restore.
    assert restored.in_flight is in_flight and not restored.delivered
    message = SimpleNamespace(message_id="m_1", attachments=({"name": "long.wav"},))
    ((item, _key, next_start),) = RequestService._restored_receipts(message, {"k1": restored})
    from src.desktop.requests import _project

    _project((item, _key, next_start), restored)
    assert item["status"] == status
    # The recording's own length comes from the original receipt, not the restored range.
    assert item["duration_s"] == 1201.0 and next_start == 1199.0


async def test_retiring_a_deleted_conversations_files_is_careful_and_never_raises(
        tmp_path, monkeypatch, caplog):
    async def steps(ctx):
        import shutil

        from src.audio import store as clip_store
        from src.discord.attachments import AttachmentProcessor

        root = AttachmentProcessor(
            temp_dir=ctx.core.engine.deps.get_config().attachments.temp_directory).temp_dir
        root.mkdir(parents=True, exist_ok=True)
        # Only a conversation's own identity is ever a path.
        (root.parent / "elsewhere").mkdir(exist_ok=True)
        for identity in (None, "../elsewhere", ""):
            await ctx.core._retire_conversation_files(identity)
        assert (root.parent / "elsewhere").is_dir()
        # No clip store (listening off): the workspace still goes.
        (root / "c_gone").mkdir()
        (root / "c_gone" / "note.webm").write_bytes(b"x")

        def unavailable(_message_ids):
            raise ValueError("Audio storage is unavailable.")

        monkeypatch.setattr(clip_store, "delete_message_clips", unavailable)
        await ctx.core._retire_conversation_files("c_gone")
        assert not (root / "c_gone").exists()
        # A removal that fails is left to expiry, said once in the log, and never raised.
        (root / "c_stuck").mkdir()

        def refuse(_path):
            raise PermissionError("in use")

        monkeypatch.setattr(shutil, "rmtree", refuse)
        with caplog.at_level("WARNING"):
            await ctx.core._retire_conversation_files("c_stuck")
        assert "left to expiry" in caplog.text and (root / "c_stuck").is_dir()
    await run(tmp_path, monkeypatch, steps)

