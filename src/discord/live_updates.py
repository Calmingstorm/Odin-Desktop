"""Opt-in live updates: short notes a Desktop conversation turn posts while it works.

Carried from Odin 4.35.0 (``src/discord/live_updates.py``), where the notes go to
Discord. Desktop posts them into the conversation instead: the top-level
``live_updates`` setting (default off) is one switch for every conversation. With
the setting off nothing here runs: a conversation turn never passes the
capability, so no segment exists and every request, delivery and checkpoint is
what it was before.

A *segment* is one running stretch of a turn: the fresh turn, or one resume of
it. Its life:

1. **Permission.** A conversation turn (or a resumed one) opens a segment only
   when the setting is on and the engine is not closing. A segment that started
   off never gains notes.
2. **Request overlay.** Each physical request appends ``LIVE_UPDATES_SECTION``
   to the system prompt, but only while the live setting is on and the request
   carries tools. The stored and checkpointed prompts never contain it.
3. **Candidate.** A response with tool calls whose whole text is one line
   starting ``Update: `` is a note candidate, if its request carried the
   section. The label marks a deliberate note; it is not posted (Odin 4.35.2),
   so the candidate keeps only the text after it. It is armed once the batch is
   durable and released at the first sibling call that is really about to run.
4. **Sending.** One worker per segment commits in order, one note message at a
   time, as an ``update`` message of the request through Desktop's durable
   delivery: no notification, never unread. Notes that wait behind a send are
   merged into one message. A note older than the newest admitted steer is
   dropped, as is anything while the setting is off or once the engine closes.
5. **Close.** Turn end closes admission synchronously and drops unsent notes;
   an ordinary finish waits only for the one send already started, so no note
   lands after the final reply.

Diagnostics are counts only, on the ordinary logger: no note text and no raw
exception payloads.
"""

from __future__ import annotations

import asyncio
import itertools
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ..odin_log import get_logger
from .response_guards import scrub_response_secrets

if TYPE_CHECKING:
    from .channel_state import ChatTurnInbox

log = get_logger("discord")

#: Added to a request only while a permitted segment's setting is on. Odin's
#: text (Odin 4.35.3, approved by Aaron 2026-12-15: notes at each stage and
#: before long steps), with "one short public Discord line" changed to "one
#: short line in the conversation"; existing prompt text is untouched.
LIVE_UPDATES_SECTION = (
    "## Live Updates\n"
    "Only with tool calls in the same response, add one short line in the conversation starting "
    'with "Update: " when you start each stage of the work (for example gathering information, '
    "making changes, checking results), before a step that may take more than about 30 seconds, "
    "and for a verified finding or a change of plan. Several notes per task are normal; only "
    "these notes may announce work and exceed one update per task. Don't add one to every tool "
    "call, and respect requests for silence. No reasoning, private details, questions or "
    "unverified claims. Never send a note alone. Finish the work and answer as usual."
)
NOTE_LABEL = "Update: "
#: The largest note message, counted in UTF-16 units, separators included (Odin's
#: Discord message limit, kept so a note stays a short line).
MESSAGE_LIMIT = 2000
_SEPARATOR = "\n"
_STOPPED = "stopped"


def public_note(text: object) -> str | None:
    """The note a response's text carries, or ``None``.

    The whole stripped text must be one line that starts with ``Update: ``
    (stripping guarantees something follows the label). Nothing is mined out
    of longer prose. The returned line still has its label; ``note_text``
    gives what is posted.
    """
    if not isinstance(text, str):
        return None
    note = text.strip()
    if not note.startswith(NOTE_LABEL) or len(note.splitlines()) != 1:
        return None
    return note


def note_text(note: str) -> str:
    """What a note posts: its text after the ``Update: `` label (Odin 4.35.2).

    The label only tells a deliberate note from other text in the response;
    in the conversation the note reads as a plain sentence."""
    return note[len(NOTE_LABEL) :].strip()


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def merge_notes(notes: list[str], limit: int = MESSAGE_LIMIT) -> tuple[list[str], int, int]:
    """Whole notes, in order, that fit one message: the newest are kept.

    Returns ``(kept, oversized, overflow)``: a single note longer than the
    limit is dropped as oversized; older notes that no longer fit are dropped
    as overflow. Notes are never cut.
    """
    usable = [note for note in notes if _units(note) <= limit]
    oversized = len(notes) - len(usable)
    kept: list[str] = []
    size = 0
    for note in reversed(usable):
        extra = _units(note) + (_units(_SEPARATOR) if kept else 0)
        if size + extra > limit:
            break
        kept.insert(0, note)
        size += extra
    return kept, oversized, len(usable) - len(kept)


@dataclass(slots=True)
class _Candidate:
    text: str
    steer_mark: int


def _outcome(task: asyncio.Task) -> str:
    """What a finished send proves: confirmed, rejected, unknown or unresolved."""
    if task.cancelled():
        return "unresolved"
    error = task.exception()
    if error is None:
        return task.result()
    if isinstance(error, PermissionError):
        return "rejected"  # the delivery refused a request that is no longer admitted
    return "unknown"


#: Desktop has no gateway attachments: every segment belongs to the one engine
#: generation, which ends when the engine closes.
ENGINE_GENERATION = 1


class LiveUpdateHub:
    """Process-wide admission for notes: the engine fence (no note once the
    engine closes), same-conversation order and the note sender."""

    def __init__(self) -> None:
        self._sender: Callable[[LiveUpdateSegment, str], Awaitable[Any]] | None = None
        self._closed = False
        self._serials = itertools.count(1)
        #: (conversation id, generation) -> serial of the segment whose note
        #: send is in flight there.
        self._outstanding: dict[tuple[str, int], int] = {}
        self._sends: set[asyncio.Task] = set()

    # -- sender ------------------------------------------------------------

    def bind_sender(self, sender: Callable[[LiveUpdateSegment, str], Awaitable[Any]]) -> None:
        """Install the note sender (the engine's durable delivery)."""
        self._sender = sender

    def close_permanently(self) -> None:
        """Engine close: no note is admitted or sent from here on."""
        self._closed = True

    def current_generation(self) -> int | None:
        """The generation a new segment belongs to, or None once closed."""
        if self._closed or self._sender is None:
            return None
        return ENGINE_GENERATION

    def owns(self, generation: int | None) -> bool:
        return (
            not self._closed
            and self._sender is not None
            and generation == ENGINE_GENERATION
        )

    # -- segments ----------------------------------------------------------

    def open_segment(
        self,
        *,
        channel: Any,
        generation: int | None,
        live: Callable[[], bool],
        turn_id: str,
        context: Any = None,
    ) -> LiveUpdateSegment | None:
        """A segment for a turn the setting covers, or ``None`` once the
        engine is closing. ``context`` is the request the notes belong to."""
        if not self.owns(generation):
            return None
        return LiveUpdateSegment(
            self,
            channel=channel,
            generation=generation,
            live=live,
            turn_id=turn_id,
            serial=next(self._serials),
            context=context,
        )

    def earlier_send_outstanding(self, segment: LiveUpdateSegment) -> bool:
        owner = self._outstanding.get(segment.channel_key)
        return owner is not None and owner != segment.serial

    def start_send(self, segment: LiveUpdateSegment, payload: str, notes: int) -> asyncio.Task:
        key = segment.channel_key
        self._outstanding[key] = segment.serial
        segment.sending_notes = notes
        segment.entered_library = False
        task = asyncio.create_task(
            self._send(segment, payload, notes, segment.steer_sequence()),
            name=f"live-update-{segment.serial}",
        )
        self._sends.add(task)

        def settled(done: asyncio.Task) -> None:
            self._sends.discard(done)
            if self._outstanding.get(key) == segment.serial:
                del self._outstanding[key]
            segment.settle(done)

        task.add_done_callback(settled)
        return task

    async def _send(
        self, segment: LiveUpdateSegment, payload: str, notes: int, steer_mark: int
    ) -> str:
        # Last check inside the owned task, immediately before the library.
        if segment.closed_by_stop() or not segment.live() or not self.owns(segment.generation):
            return "dropped"
        # The worker filtered before merging, without yielding. A steer in
        # the task handoff therefore supersedes every line of this payload.
        if segment.steer_sequence() > steer_mark:
            return "steered"
        segment.entered_library = True
        segment.stats["submitted"] += notes
        segment.stats["sends"] += 1
        sender = self._sender
        if sender is None:  # unreachable: owns() required a sender
            raise PermissionError("No live-update sender")
        await sender(segment, payload)
        return "confirmed"

    def has_sends(self) -> bool:
        return bool(self._sends) or bool(self._outstanding)

    async def drain_sends(self, timeout: float) -> None:
        """Engine close, after ``close_permanently``: give note commits already
        inside the delivery a bounded moment to finish. A commit is one local
        transaction, so nothing is cancelled half-way; what remains is left to
        the event loop's own shutdown."""
        tasks = [task for task in self._sends if not task.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)


class LiveUpdateSegment:
    """One running segment's notes: candidate, queue, worker and close."""

    def __init__(
        self,
        hub: LiveUpdateHub,
        *,
        channel: Any,
        generation: int | None,
        live: Callable[[], bool],
        turn_id: str,
        serial: int,
        context: Any = None,
    ) -> None:
        self._hub = hub
        self.channel = channel
        self.context = context
        self.generation = generation
        self._live = live
        self.turn_id = turn_id
        self.serial = serial
        self.channel_key = (str(getattr(channel, "id", "")), generation if generation else 0)
        self.stats: Counter[str] = Counter(generated=0, submitted=0, sends=0)
        self.sending_notes = 0
        self.entered_library = False
        #: Whether the latest physical request carried the section.
        self.attempt_carried = False
        self._inbox: Callable[[], ChatTurnInbox | None] = lambda: None
        self._cancel: asyncio.Event | None = None
        self._closed = False
        self._staged: _Candidate | None = None
        self._armed: _Candidate | None = None
        self._pending: list[_Candidate] = []
        self._worker: asyncio.Task | None = None
        self._send: asyncio.Task | None = None
        self._summarized = False

    # -- binding -----------------------------------------------------------

    def bind(
        self,
        inbox: Callable[[], ChatTurnInbox | None],
        cancel: asyncio.Event,
        *,
        context: Any = None,
    ) -> None:
        """Read the turn's steering inbox and stop event (both live objects).

        ``context`` (Desktop) is the request the turn really runs under. A
        resumed turn runs under a new request generation, admitted after its
        segment was opened, so it rebinds here; the delivery refuses any other
        generation."""
        self._inbox = inbox
        self._cancel = cancel
        if context is not None:
            self.context = context

    def live(self) -> bool:
        try:
            return bool(self._live())
        except Exception:
            return False

    def closed_by_stop(self) -> bool:
        if self._cancel is not None and self._cancel.is_set():
            self.close(_STOPPED)
        return self._closed

    def _drop(self, reason: str, count: int = 1) -> None:
        if count:
            self.stats[f"dropped_{reason}"] += count

    def steer_sequence(self) -> int:
        inbox = self._inbox()
        return inbox.inbox_sequence if inbox is not None else 0

    def _steered(self, candidate: _Candidate) -> bool:
        return self.steer_sequence() > candidate.steer_mark

    # -- request overlay ---------------------------------------------------

    def request_prompt(self, prompt: str, *, has_tools: bool) -> str:
        """The physical request's system prompt; records whether it carried
        the section. Called by the gateway right before the provider call."""
        carried = bool(has_tools) and not self._closed and self.live()
        self.attempt_carried = carried
        return f"{prompt}\n\n{LIVE_UPDATES_SECTION}" if carried else prompt

    def request_started(self) -> None:
        self.attempt_carried = False

    # -- candidate ---------------------------------------------------------

    def stage(self, text: object, *, steer_mark: int) -> None:
        """A response with tool calls was added to the transcript."""
        self._staged = None
        if self._closed or not self.attempt_carried:
            return
        note = public_note(text)
        if note is None:
            return
        self.stats["generated"] += 1
        self._staged = _Candidate(note_text(note), steer_mark)

    def arm(self) -> None:
        """The batch and its intents are durable; its first real dispatch releases."""
        self._armed, self._staged = self._staged, None

    def discard(self, reason: str) -> None:
        """The batch was rejected before anything ran."""
        if self._staged is not None or self._armed is not None:
            self._drop(reason)
        self._staged = self._armed = None

    def release(self) -> None:
        """A sibling call passed admission, parsing, permission and RUNNING."""
        candidate, self._armed = self._armed, None
        if candidate is not None:
            self._admit(candidate)

    def disarm(self) -> None:
        """The batch settled: a note no call released is not posted."""
        if self._armed is not None:
            self._drop("not_dispatched")
            self._armed = None

    # -- sending -----------------------------------------------------------

    def _admit(self, candidate: _Candidate) -> None:
        if self.closed_by_stop():
            self._drop("closed")
            return
        if not self.live():
            self._drop("paused")
            return
        if not self._hub.owns(self.generation):
            self._drop("engine_closed")
            return
        if self._steered(candidate):
            self._drop("steered")
            return
        if self._hub.earlier_send_outstanding(self):
            self._drop("earlier_segment")
            return
        try:
            candidate.text = scrub_response_secrets(candidate.text)
        except Exception:
            self._drop("scrub_failed")
            return
        # Bound the queue *while* a send is blocked. Waiting until it settles
        # would retain every response, including individually oversized ones.
        try:
            if _units(candidate.text) > MESSAGE_LIMIT:
                self._drop("oversized")
                return
        except UnicodeEncodeError:
            self._drop("invalid_text")
            return
        if self._pending:
            fresh = [item for item in self._pending if not self._steered(item)]
            self._drop("steered", len(self._pending) - len(fresh))
            # All items passed the single-note limit, so the newest whole
            # notes are a suffix. Retain their individual steering marks.
            _, _, overflow = merge_notes([item.text for item in fresh] + [candidate.text])
            self._drop("overflow", overflow)
            self._pending = fresh[overflow:]
        self._pending.append(candidate)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(
                self._run_worker(), name=f"live-update-worker-{self.serial}"
            )
            self._worker.add_done_callback(_observe)

    async def _run_worker(self) -> None:
        while self._pending and not self.closed_by_stop():
            batch, self._pending = self._pending, []
            fresh = [candidate for candidate in batch if not self._steered(candidate)]
            self._drop("steered", len(batch) - len(fresh))
            if not fresh:
                continue
            if not self.live():
                self._drop("paused", len(fresh))
                continue
            if not self._hub.owns(self.generation):
                self._drop("engine_closed", len(fresh))
                continue
            if self._hub.earlier_send_outstanding(self):
                self._drop("earlier_segment", len(fresh))
                continue
            try:
                payload = scrub_response_secrets(_SEPARATOR.join(item.text for item in fresh))
                oversized = _units(payload) > MESSAGE_LIMIT
            except Exception:
                self._drop("scrub_failed", len(fresh))
                continue
            if oversized:
                self._drop("oversized", len(fresh))
                continue
            send = self._hub.start_send(self, payload, len(fresh))
            self._send = send
            try:
                await asyncio.shield(send)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass  # the send's own settlement records the outcome

    def settle(self, task: asyncio.Task) -> None:
        """Record one send's outcome; after the summary, as a late delta."""
        outcome = _outcome(task)
        notes, self.sending_notes = self.sending_notes, 0
        if not notes:  # already accounted synchronously at close
            return
        if not self.entered_library:
            self._drop("steered" if outcome == "steered" else "before_send", notes)
            return
        self.stats[outcome] += notes
        if self._summarized:
            log.info(
                "Live updates turn=%s segment=%d send=%d settled late: %s=%d",
                self.turn_id,
                self.serial,
                self.stats["sends"],
                outcome,
                notes,
            )

    # -- close -------------------------------------------------------------

    def close(self, reason: str) -> None:
        """Stop admitting notes (synchronous, irreversible) and drop unsent ones.

        A send already inside the library keeps going under its own task."""
        if self._closed:
            return
        self._closed = True
        unsent = len(self._pending) + (self._staged is not None) + (self._armed is not None)
        self._drop(f"closed_{reason}", unsent)
        self._pending.clear()
        self._staged = self._armed = None
        if self.sending_notes and not self.entered_library:
            # The task owns the payload, but the library has not seen it.
            # The synchronous closed fence guarantees it never will.
            self._drop("before_send", self.sending_notes)
            self.sending_notes = 0
        worker = self._worker
        if worker is not None and not worker.done():
            worker.cancel()

    async def finish(self, *, wait_for_started_send: bool, reason: str) -> None:
        """Close; on an ordinary finish wait only for the send already started."""
        self.close(reason)
        send = self._send
        if wait_for_started_send and self.entered_library and send is not None and not send.done():
            await asyncio.wait({send})
        self.summarize()

    def summarize(self) -> None:
        if self._summarized:
            return
        send = self._send
        if send is not None and send.done() and self.sending_notes:
            # A task may have completed one event-loop tick before its callback.
            self.settle(send)
        self._summarized = True
        outstanding = int(bool(self.sending_notes))
        counts = " ".join(f"{key}={value}" for key, value in sorted(self.stats.items()))
        log.info(
            "Live updates turn=%s segment=%d send=%d channel=%s %s outstanding=%d pending_notes=%d",
            self.turn_id,
            self.serial,
            self.stats["sends"],
            self.channel_key[0],
            counts,
            outstanding,
            self.sending_notes,
        )


def _observe(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception() is not None:
        log.warning("Live updates worker failed: %s", type(task.exception()).__name__)
