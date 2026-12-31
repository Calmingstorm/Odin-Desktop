"""Durable step-three admission and task-owned binding to the retained engine."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import stat
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from uuid import uuid4

from ..discord.response_guards import scrub_response_secrets
from ..error_presentation import format_user_facing_error
from ..turn_state.codec import compute_content_digest
from ..turn_state.durability import TurnDurability
from ..turn_state.store import TurnKey, TurnStatus
from .commands import canonical_json, response_error
from .conversations import ConversationError, domain_transaction, now, require_string
from .errors import NoLLMProviderError
from .package_status import product_version
from .platform.variants import windows_variant

REQUEST_SCHEMA = {
    "desktop_requests": {"request_id", "conversation_id", "message_id", "owner", "generation",
                         "state", "text", "attachments", "created_at", "started_at", "ended_at",
                         "unknown_effects", "ledger_generation"},
    "desktop_submissions": {"client_submission_id", "binding", "response"},
}
_execution = ContextVar("desktop_engine_execution", default=None)


# Suspended requests whose audio receipts are held for a later generation, at most.
_HELD_RECEIPTS = 256
# Odin's receipt for an original attachment names its message and position (src/audio upload),
# and a part shorter than its recording says where listening continues (src/audio evidence).
_ORIGINAL_AUDIO = re.compile(r"; message=(?P<message>[^;\]]*); item=(?P<item>\d+);")
_CONTINUES = re.compile(r"; deferred to [^;\]]*, continue with start_s=(?P<start>\d+(?:\.\d+)?) ")
_TOTAL = re.compile(r"; prepared [^;\]]* of (?P<total>\d+(?:\.\d+)?)s;")


def _project(entry, evidence) -> None:
    """A receipt entry's status from its audio as it stands: heard (and where listening
    continues), kept to listen to later, or a send whose delivery is unknown. Anything else keeps
    what the entry already says, such as a preparation failure or an earlier confirmed send."""
    item, _key, next_start = entry
    if evidence.delivered:
        item["status"] = "sent"
        item.pop("reason", None)
        if next_start is not None:
            item["deferred_start_s"] = next_start
    elif evidence.in_flight:
        item["status"] = "unknown"
        item.pop("reason", None)
    elif evidence.observation.startswith("[Audio deferred:"):
        item["status"] = "deferred"
        item.pop("reason", None)


def _audio_evidence(value, found=None, depth=0):
    """Every piece of audio evidence in a turn's messages, by its key."""
    from ..audio import AudioEvidence

    found = {} if found is None else found
    if isinstance(value, AudioEvidence):
        found[value.key] = value
    elif depth < 8 and isinstance(value, dict):
        for item in value.values():
            _audio_evidence(item, found, depth + 1)
    elif depth < 8 and isinstance(value, (list, tuple)):
        for item in value:
            _audio_evidence(item, found, depth + 1)
    return found
OWNER_NAME = "Owner"
_DISPLAY_NAME_CHARS = 40
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


@windows_variant("src.desktop.platform.windows_desktop:owner_display_name")
def owner_display_name(config_dir) -> str:
    """What Odin calls you: the name set in Settings, General, Your profile.

    Odin uses your Discord display name the same way. The app keeps the name in the profile's
    ``display-profile/profile.json``; it is read under the app's own rules. The folder must be a
    private directory you own, the file is opened without following a link or waiting on a
    special file, and the name is one line of at most 40 characters. Anything else means the
    default, "Owner".
    """
    if config_dir is None:
        return OWNER_NAME
    folder = os.path.join(os.fspath(config_dir), "display-profile")
    try:
        info = os.lstat(folder)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            return OWNER_NAME
        descriptor = os.open(os.path.join(folder, "profile.json"),
                             os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return OWNER_NAME
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
            return OWNER_NAME
        data = json.loads(os.read(descriptor, 4097).decode("utf-8"))
    except (OSError, ValueError):
        return OWNER_NAME
    finally:
        os.close(descriptor)
    name = data.get("name") if isinstance(data, dict) else None
    if (not isinstance(name, str) or not name.strip() or len(name) > _DISPLAY_NAME_CHARS
            or _CONTROL_CHARS.search(name)):
        return OWNER_NAME
    return name


@dataclass(frozen=True, slots=True)
class LocalAuthor:
    id: str
    display_name: str

    def __str__(self):
        return self.display_name


@dataclass(frozen=True, slots=True)
class LocalChannel:
    id: str
    name: str


@dataclass(frozen=True, slots=True)
class EngineRequest:
    conversation_id: str
    request_id: str
    generation: int
    owner_id: str
    owner_name: str
    message_id: str
    content: str
    channel: LocalChannel
    author: LocalAuthor
    _seal: object = field(repr=False, compare=False)
    attachments: tuple = ()
    allowed_tools: None = None
    _odin_source: str = "conversation"

    @property
    def id(self):
        # The retained engine's message identity is the durable request, not
        # the separate visible transcript message or a content-derived hash.
        return self.request_id

    @property
    def turn_key(self):
        return TurnKey("conversation", self.conversation_id, self.request_id)

    @property
    def request_context(self):
        from .delivery import RequestContext

        return RequestContext(self.conversation_id, self.request_id, self.generation,
                              self.owner_id, self.message_id)


class RequestService:
    def __init__(self, store, conversations, transcript, *, engine, permissions,
                 authority, delivery, attachments=None):
        self.store, self.conversations, self.transcript = store, conversations, transcript
        self.events = conversations.events
        self.engine, self.permissions, self.authority = engine, permissions, authority
        self.delivery, self.attachments = delivery, attachments
        self._seal = object()
        self._workers = {}
        self._tasks = set()
        self._background_active = {}
        self._background_finalizing = set()
        self._closed = False
        self._session_epochs = {}
        self._held_receipts = {}
        self._turn_handles = {}
        self._retry_at = {}
        runner = getattr(engine, "runner", None)
        if runner is not None:
            runner._record_throttle = self.record_throttle
            runner._record_tool_detail = self.record_tool_detail
            runner._assert_bound_request = self.assert_bound_request
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_requests (
                request_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL,
                message_id TEXT NOT NULL, owner TEXT NOT NULL,
                generation INTEGER NOT NULL, state TEXT NOT NULL, text TEXT NOT NULL,
                attachments TEXT NOT NULL, created_at TEXT NOT NULL,
                started_at TEXT, ended_at TEXT, unknown_effects TEXT NOT NULL,
                ledger_generation TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_submissions (
                client_submission_id TEXT PRIMARY KEY, binding TEXT NOT NULL,
                response TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_background_requests (
                request_id TEXT PRIMARY KEY, kind TEXT NOT NULL, run_id TEXT NOT NULL,
                parent_request_id TEXT, binding TEXT NOT NULL,
                UNIQUE(kind,run_id))""")
            # Upgrade step-three profiles made before execution lineage existed.
            # Those profiles refused reset while work ran, so the most recent
            # notice at start time is unambiguous. Queued work stays unbound.
            db.execute("""INSERT OR IGNORE INTO desktop_request_context
                SELECT r.request_id,r.conversation_id,COALESCE((
                    SELECT MAX(m.position) FROM desktop_messages m
                    WHERE m.conversation_id=r.conversation_id AND m.created_at<=r.started_at
                    AND json_extract(m.record,'$.context_reset')=1),0)
                FROM desktop_requests r JOIN desktop_conversations c ON c.id=r.conversation_id
                WHERE r.started_at IS NOT NULL""")
        conversations.state_provider = self
        audit = getattr(engine.deps, "audit", None)
        if audit is not None and hasattr(audit, "set_event_callback"):
            previous = getattr(audit, "_event_callback", None)

            async def observe(entry):
                await self.observe_tool_event(entry)
                if previous is not None:
                    await previous(entry)

            audit.set_event_callback(observe)

    def recover_interrupted(self):
        """Project crash-owned work as interrupted, never replay it as queued."""
        with self.store.transaction() as db:
            rows = list(db.execute("SELECT * FROM desktop_requests WHERE state IN "
                                   "('running','stop_requested')"))
            for row in rows:
                message = self.fetch_request(row["conversation_id"], row["request_id"])
                self._finish(message, "interrupted")
            # A manager may have been admitted just before the core died. It is
            # retained as interrupted, never handed to the foreground queue.
            db.execute("UPDATE desktop_requests SET state='interrupted',ended_at=? "
                       "WHERE state='admitted' AND request_id IN "
                       "(SELECT request_id FROM desktop_background_requests)", (now(),))

    def get_request(self, request_id):
        row = self.store.connection.execute(
            "SELECT * FROM desktop_requests WHERE request_id=?", (request_id,)).fetchone()
        return dict(row) if row is not None else None

    def current_request(self):
        """Return the current sealed envelope only inside its admitted task."""
        binding = _execution.get()
        if not binding or binding[0] is not self:
            raise PermissionError("No current admitted request")
        self.assert_request(binding[2])
        return binding[2]

    def current_bound_request(self):
        """Read the admitted envelope in an inherited native-tool child task."""
        binding = _execution.get()
        if not binding or binding[0] is not self:
            raise PermissionError("No current admitted request")
        self.assert_bound_request(binding[2])
        return binding[2]

    def is_background(self, message):
        return self.store.connection.execute(
            "SELECT 1 FROM desktop_background_requests WHERE request_id=?",
            (message.request_id,)).fetchone() is not None

    def register_background(self, parent_message, kind, run_id, text, *, conversation_id=None):
        """Admit a manager-owned child from an actually executing request.

        Registration persists a new execution identity before a manager starts it.
        A destination cannot be supplied by model-generated owner-shaped objects.
        """
        self.assert_bound_request(parent_message)
        cid = conversation_id or parent_message.conversation_id
        self.conversations.get(cid)
        return self._register_background(kind, run_id, text, cid, parent_message.owner_id,
                                         parent_message.request_id)

    def _register_background(self, kind, run_id, text, cid, owner, parent=None):
        if self._closed:
            raise PermissionError("The core is quiescing")
        if kind not in {"agent", "task", "loop", "loop_iteration", "process",
                        "schedule", "workflow"}:
            raise ValueError("Unknown background work kind")
        require_string(run_id, "run_id")
        if type(text) is not str:
            raise ValueError("Background request text must be a string")
        if not self.permissions.is_owner(owner) or owner != self.authority.owner_id:
            raise PermissionError("Background work requires its authenticated profile owner")
        binding = canonical_json([kind, run_id, cid, owner, parent, text])
        with self.store.transaction() as db:
            old = db.execute("SELECT request_id,binding FROM desktop_background_requests "
                             "WHERE kind=? AND run_id=?", (kind, run_id)).fetchone()
            if old is not None:
                if old["binding"] != binding:
                    raise PermissionError("Background run identity is already bound")
                return self.fetch_request(cid, old["request_id"])
            rid, mid = "r_" + uuid4().hex, "m_" + uuid4().hex
            db.execute("""INSERT INTO desktop_requests VALUES
                (?,?,?,?,1,'admitted',?,'[]',?,NULL,NULL,'[]',NULL)""",
                       (rid, cid, mid, owner, text, now()))
            db.execute("INSERT INTO desktop_background_requests VALUES (?,?,?,?,?)",
                       (rid, kind, run_id, parent, binding))
            epoch = self.conversations._row(cid)["context_position"]
            db.execute("INSERT INTO desktop_request_context VALUES (?,?,?)", (rid, cid, epoch))
        return self.fetch_request(cid, rid)

    @asynccontextmanager
    async def background_execution(self, message, *, settle=True):
        """Bind one durable background identity to one task, without replay.

        The retained managers still own budgets, cancellation and completion. This
        only supplies the same task-owned authority and durable destination as a
        foreground request. It does not acquire a foreground conversation slot.
        """
        self.assert_preserved_request(message)
        with self.store.transaction() as db:
            child = db.execute("SELECT 1 FROM desktop_background_requests WHERE request_id=?",
                               (message.request_id,)).fetchone()
            row = self.binding(message.conversation_id, message.request_id, message.generation)
            allowed = {"admitted"} if settle else {"admitted", "running"}
            if (child is None or row is None or row["state"] not in allowed or self._closed
                    or message.request_id in self._background_active):
                raise PermissionError("Background execution is no longer admitted")
            db.execute("UPDATE desktop_requests SET state='running',started_at=? "
                       "WHERE request_id=? AND state='admitted'", (now(), message.request_id))
        task = asyncio.current_task()
        self._background_active[message.request_id] = task
        tracked = task in self._tasks
        self._tasks.add(task)
        owner = self.authority.authenticate_local(peer_uid=self.authority.owner_uid)
        owner_token = self.permissions.set_request_owner(owner)
        token = _execution.set((self, task, message))
        try:
            yield message
        except asyncio.CancelledError:
            if settle:
                try:
                    await self._finish_background_files(message)
                finally:
                    self._finish(message, "interrupted")
            raise
        except BaseException:
            if settle:
                try:
                    await self._finish_background_files(message)
                finally:
                    self._finish(message, "failed")
            raise
        else:
            if settle:
                try:
                    await self._finish_background_files(message)
                except BaseException:
                    self._finish(message, "failed")
                    raise
                else:
                    self._finish(message, "completed")
        finally:
            _execution.reset(token)
            self.permissions.reset_request_owner(owner_token)
            if not tracked:
                self._tasks.discard(task)
            self._background_active.pop(message.request_id, None)
            self._background_finalizing.discard(message.request_id)

    async def _finish_background_files(self, message):
        # Fence producer callbacks before publication's drain yields. Only the
        # admitted finalizer may convert the already durable artifact bytes.
        self._background_finalizing.add(message.request_id)
        finish_staged = getattr(self.delivery, "finish_staged", None)
        if finish_staged is not None:
            await finish_staged(message.request_context)

    async def finish_background(self, message, outcome):
        """Flush explicit producer files while the exact manager run is bound."""
        try:
            async with self.background_execution(message, settle=False):
                await self._finish_background_files(message)
        except BaseException:
            outcome = "failed"
            raise
        finally:
            self.settle_background(message, outcome)

    def queue_background_finish(self, message, outcome, *, on_finished=None):
        """Track the final publication barrier even after its manager exits."""
        task = asyncio.create_task(self.finish_background(message, outcome))
        self._tasks.add(task)

        def finished(done):
            self._tasks.discard(done)
            if not done.cancelled():
                # Conversion/commit failure preserves durable bytes, not replay.
                done.exception()
            if on_finished is not None:
                on_finished()

        task.add_done_callback(finished)
        return task

    def settle_background(self, message, outcome):
        """Project the manager's actual terminal result, never its cancel ACK."""
        self.assert_preserved_request(message)
        if not self.is_background(message):
            raise PermissionError("Expected an admitted background request")
        states = {"completed": "completed", "success": "completed", "failed": "failed",
                  "failure": "failed", "cancelled": "cancelled", "killed": "cancelled",
                  "interrupted": "interrupted", "timed_out": "failed",
                  "suspended": "suspended", "unknown": "interrupted"}
        if outcome not in states:
            raise ValueError("Expected an actual background settlement")
        with self.store.transaction() as db:
            db.execute("UPDATE desktop_requests SET state='running' WHERE request_id=? "
                       "AND state='admitted'", (message.request_id,))
            self._finish(message, states[outcome])

    def binding(self, conversation_id, request_id, generation):
        row = self.get_request(request_id)
        return row if (row and row["conversation_id"] == conversation_id
                       and type(generation) is int and row["generation"] == generation) else None

    def _owner(self):
        if not self.permissions.is_owner(self.authority.owner_id):
            raise ConversationError("unauthorized", "Authenticated profile owner required")
        return self.authority.owner_id

    def handle(self, method, params):
        if method != "submission.send":
            return response_error("capability_unavailable",
                                  "Request service does not serve this method")
        try:
            return {"ok": True, "result": self.submit(params)}
        except ConversationError as error:
            return error.response()

    def submit(self, params):
        """Ordinary admission; transport intake must use handle_async first."""
        if type(params) is not dict:
            raise ConversationError("bad_request", "Method params must be an object")
        owner = self._owner()
        sid = require_string(params.get("client_submission_id"), "client_submission_id")
        cid = require_string(params.get("conversation_id"), "conversation_id")
        text = params.get("text")
        attachments = params.get("attachments", [])
        binding = canonical_json(params)
        with domain_transaction(self.store) as db:
            old = db.execute("SELECT binding,response FROM desktop_submissions "
                             "WHERE client_submission_id=?", (sid,)).fetchone()
            if old is not None:
                if old[0] != binding:
                    raise ConversationError("id_conflict", "Submission ID is already bound")
                answer = json.loads(old[1])
                if "refused" in answer:
                    refused = answer["refused"]
                    raise ConversationError(refused["code"], refused["message"],
                                            refused.get("disposition", "rejected"))
                return answer
            self.conversations.get(cid)
            if type(text) is not str or type(attachments) is not list:
                raise ConversationError("bad_request", "Invalid text or attachments")
            if not text.strip() and not attachments:
                raise ConversationError("bad_request", "A message needs text or attachments")
            if self._closed:
                raise ConversationError("busy", "The core is quiescing", "not_dispatched")
            rid, mid = "r_" + uuid4().hex, "m_" + uuid4().hex
            metadata = []
            if attachments:
                if self.attachments is None:
                    raise ConversationError("capability_unavailable",
                                            "Attachment service unavailable")
                try:
                    metadata = self.attachments.adopt_for_submission(db, cid, rid, mid, attachments)
                except Exception as error:
                    if hasattr(error, "code"):
                        raise ConversationError(error.code, error.message,
                                                error.disposition) from None
                    raise
            db.execute("""INSERT INTO desktop_requests VALUES (?,?,?,?,1,'queued',?,?,?,NULL,
                          NULL,'[]',NULL)""",
                       (rid, cid, mid, owner, text, canonical_json(metadata), now()))
            self.transcript.commit(cid, "user", text, id=mid, request_id=rid,
                                   client_submission_id=sid, attachments=metadata)
            self.events.append("request.queued", {"kind": "request", "id": rid},
                               {"conversation_id": cid, "request_id": rid, "generation": 1})
            response = {"disposition": "accepted", "request_id": rid, "message_id": mid}
            db.execute("INSERT INTO desktop_submissions VALUES (?,?,?)",
                       (sid, binding, canonical_json(response)))
            return response

    async def handle_async(self, method, params, *, controls):
        """Consume bare resume before attachments, prompt construction or history.

        Reserve a submission receipt before awaited checks. Lost ACKs and
        restarts cannot reinterpret recognized commands as fresh execution.
        """
        if method != "submission.send":
            return self.handle(method, params)
        try:
            if type(params) is not dict:
                raise ConversationError("bad_request", "Method params must be an object")
            owner = self._owner()
            sid = require_string(params.get("client_submission_id"), "client_submission_id")
            cid = require_string(params.get("conversation_id"), "conversation_id")
            text, attachments = params.get("text"), params.get("attachments", [])
            binding = canonical_json(params)
            from ..discord.turn_resume import TurnResumeManager
            with domain_transaction(self.store) as db:
                old = db.execute("SELECT binding,response FROM desktop_submissions "
                                 "WHERE client_submission_id=?", (sid,)).fetchone()
                if old is not None:
                    if old[0] != binding:
                        raise ConversationError("id_conflict", "Submission ID is already bound")
                    answer = json.loads(old[1])
                    if "refused" in answer:
                        return {"ok": False, "error": answer["refused"]}
                    return {"ok": True, "result": answer}
                self.conversations.get(cid)
                if type(text) is not str or type(attachments) is not list:
                    raise ConversationError("bad_request", "Invalid text or attachments")
                if not TurnResumeManager.is_resume_trigger(text):
                    return {"ok": True, "result": self.submit(params)}
                row = db.execute("""SELECT * FROM desktop_requests WHERE conversation_id=?
                    AND state IN ('suspended','interrupted')
                    ORDER BY (owner=?) DESC, COALESCE(ended_at,created_at) DESC,
                    request_id DESC LIMIT 1""", (cid, owner)).fetchone()
                if row is None:
                    return {"ok": True, "result": self.submit(params)}
                if attachments:
                    # 1.11.0: a resume continues the preserved work as it was, so it takes no
                    # new content; refused rather than resumed with the attachments dropped
                    # (a recording has no other copy) or turned into fresh execution. The
                    # refusal is this submission's answer: its ID gets it again, whatever came
                    # after.
                    refused = ConversationError(
                        "bad_request", f"“{text.strip()}” resumes the stopped request as it was, "
                        "so it can't take attachments. Send it alone to resume that request, or "
                        "send your attachments with other words.").response()
                    db.execute("INSERT INTO desktop_submissions VALUES (?,?,?)",
                               (sid, binding, canonical_json({"refused": refused["error"]})))
                    return refused
                row = dict(row)
                pending = {"disposition": "outcome_unknown", "request_id": row["request_id"],
                           "message_id": row["message_id"]}
                db.execute("INSERT INTO desktop_submissions VALUES (?,?,?)",
                           (sid, binding, canonical_json(pending)))
            noticed = False

            def notice(body):
                nonlocal noticed
                self._owner()
                self.transcript.commit(cid, "notice", body, request_id=row["request_id"],
                                       client_submission_id=sid)
                noticed = True

            try:
                answer = await controls.dispatch("control.resume", {
                    "control_command_id": "submission-resume:" + sid,
                    "conversation_id": cid, "request_id": row["request_id"],
                    "generation": row["generation"]}, on_notice=notice)
            except Exception:
                answer = response_error("internal", "Control outcome is unknown", "outcome_unknown")
            result = {**pending, **answer.get("result", {})}
            if not noticed and result["disposition"] != "admitted":
                notice("I recognized the resume command, but resuming failed internally "
                       "while safely checking the preserved work. Nothing was resumed or "
                       "started fresh — try `resume` again later.")
            # submission.send keeps its public admission vocabulary even when
            # the accepted work is a resumed generation, not a fresh request.
            if result["disposition"] == "admitted":
                result["disposition"] = "accepted"
                # Optional clients must bind the newly admitted resume, not
                # infer a generation from bounded conversation history.
                current = self.get_request(row["request_id"])
                if current is None:
                    raise ConversationError("not_found", "Resumed request is no longer present")
                result["generation"] = current["generation"]
            with self.store.transaction() as db:
                db.execute("UPDATE desktop_submissions SET response=? WHERE client_submission_id=?",
                           (canonical_json(result), sid))
            return {"ok": True, "result": result}
        except ConversationError as error:
            return error.response()

    def record_throttle(self, message, event, source):
        """Project wait boundaries, not ticks or provider/account details."""
        self.assert_bound_request(message)
        key = (message.request_id, message.generation)
        waits = self._retry_at.get(key, {})
        previous = min(waits.values(), default=None)
        if event.kind == "throttle":
            waits[source] = time.time() + event.wait_seconds
            self._retry_at[key] = waits
        elif event.kind == "throttle_end" and source in waits:
            del waits[source]
            if not waits:
                self._retry_at.pop(key)
        else:
            return
        retry_at = min(waits.values(), default=None)
        if retry_at == previous:
            return
        self.events.append("request.throttle", {"kind": "request", "id": message.request_id},
                           {"conversation_id": message.conversation_id, "request_id": key[0],
                            "generation": key[1], "retry_at": retry_at})

    def snapshot(self, conversation_id):
        rows = [dict(row) for row in self.store.connection.execute(
            "SELECT * FROM desktop_requests WHERE conversation_id=? ORDER BY created_at,request_id",
            (conversation_id,))]
        def bind(row):
            return {"request_id": row["request_id"], "generation": row["generation"]}
        background = {row[0] for row in self.store.connection.execute(
            "SELECT request_id FROM desktop_background_requests")}
        active = [row for row in rows if row["state"] in ("running", "stop_requested")
                  and row["request_id"] not in background]
        queued = [{**bind(row), "message_id": row["message_id"]} for row in rows
                  if row["state"] == "queued"]
        terminal = [{**bind(row), "outcome": row["state"],
                     "unknown_effects": len(json.loads(row["unknown_effects"])),
                     "at": row["ended_at"]} for row in rows
                    if row["state"] in ("completed", "failed", "cancelled",
                                        "interrupted", "suspended")]
        # Resuming an old request settles a new generation now. Bounded recent
        # history must order settlements, not the request's original creation.
        terminal.sort(key=lambda item: (item["at"] or "", item["request_id"]))
        controls = []
        tables = {row[0] for row in self.store.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "desktop_controls" in tables:
            controls = [dict(row) for row in self.store.connection.execute(
                "SELECT control_command_id,kind,request_id,generation,disposition,sequence "
                "FROM desktop_controls WHERE conversation_id=? AND kind IN ('stop','steer')",
                (conversation_id,))]
            bound = {(row["request_id"], row["generation"]) for row in active}
            bound.update((row["request_id"], row["generation"]) for row in queued)
            controls = [control for control in controls
                        if (control["request_id"], control["generation"]) in bound]
        acknowledged = set()
        if "desktop_controls" in tables:
            acknowledged = {(row[0], row[1]) for row in self.store.connection.execute(
                "SELECT request_id,generation FROM desktop_controls WHERE conversation_id=? "
                "AND kind='acknowledge' AND disposition='confirmed'", (conversation_id,))}
        running = {**bind(active[0]), "started_at": active[0]["started_at"]} if active else None
        if running:
            waits = self._retry_at.get((running["request_id"], running["generation"]), {})
            retry_at = min(waits.values(), default=None)
            if retry_at is not None and retry_at > time.time():
                running["retry_at"] = retry_at
        return {"running": running,
                "queued": queued, "recent": terminal[-20:],
                # Private cleanup guard: a resumable request may predate the public window.
                "has_suspended": any(row["outcome"] == "suspended" for row in terminal),
                "unresolved": [row for row in terminal if row["unknown_effects"] and
                               (row["request_id"], row["generation"]) not in acknowledged],
                "tools": self._snapshot_tools(conversation_id, tables), "controls": controls}

    def _snapshot_tools(self, conversation_id, tables, shown=None):
        # The durable publication outbox survives event retention and sink ACKs.
        # Pair by invocation identity, not tool name or completion order.
        if "desktop_delivery_outbox" not in tables:
            return {}
        tools = {}
        for row in self.store.connection.execute("""SELECT o.payload FROM desktop_delivery_outbox o
                JOIN desktop_requests r ON r.request_id=o.request_id
                AND r.conversation_id=o.conversation_id
                WHERE o.conversation_id=? AND o.kind IN ('tool.started','tool.settled')
                AND (? IS NULL OR o.request_id IN (SELECT value FROM json_each(?)))
                ORDER BY o.event_seq""", (conversation_id, None if shown is None else 1,
                                         json.dumps(list(shown or ())))):
            frame = json.loads(row[0])
            payload = frame["payload"]
            rid, invocation = payload["request_id"], payload["invocation_id"]
            item = tools.setdefault(rid, {}).setdefault(invocation, {"invocation_id": invocation})
            if frame["type"] == "tool.started":
                item["event_seq"] = frame["seq"]
            item.update({key: payload[key] for key in
                         ("tool", "target", "summary", "outcome", "exit_code", "duration_ms")
                         if key in payload})
        return {rid: list(items.values()) for rid, items in tools.items()}

    async def observe_tool_event(self, entry):
        """Project the retained runner's existing audit fan-out, never candidates."""
        kind = entry.get("type")
        if kind not in ("tool_start", "tool_end"):
            return
        meta = entry.get("metadata") or {}
        rid = entry.get("turn_id") or meta.get("turn_id")
        invocation = entry.get("call_id") or meta.get("call_id")
        row = self.get_request(rid) if rid else None
        if (row is None or not invocation or entry.get("channel_id") != row["conversation_id"]):
            return
        from .delivery import RequestContext
        context = RequestContext(row["conversation_id"], rid, row["generation"],
                                 row["owner"], row["message_id"])
        if kind == "tool_start":
            tool = entry.get("action")
            if not tool:
                return
            details = getattr(self.delivery, "tool_details", None)
            summary = details.started(context, invocation, tool) if details else tool
            self.delivery.tool_started(context, invocation_id=invocation, tool=tool,
                                       summary=summary)
        else:
            error = entry.get("error") or meta.get("error")
            # The durable operation state, not a prose error guess, decides
            # whether an external effect's outcome is unknown.
            unknown = bool(meta.get("uncertain_outcome"))
            ledger = self.engine.deps.turn_store
            if ledger is not None:
                with ledger._write_lock:
                    op = ledger._require().execute("""SELECT state FROM operations
                        WHERE source='conversation' AND channel_id=? AND message_id=?
                        AND tool_call_id=? ORDER BY generation_seq DESC LIMIT 1""",
                        (row["conversation_id"], rid, invocation)).fetchone()
                    unknown = unknown or bool(op and op[0] in
                        ("OUTCOME_UNKNOWN", "MANUAL_RESOLUTION_REQUIRED"))
            elapsed = entry.get("execution_time_ms", meta.get("elapsed_ms", 0))
            self.delivery.tool_settled(context, invocation_id=invocation,
                outcome="unknown" if unknown else "failure" if error else "success",
                duration_ms=max(0, int(elapsed or 0)))

    def record_tool_detail(self, message, block, arguments, delivered_output):
        """Preserve the actual authorized sink output, not truncated audit text."""
        self.assert_bound_request(message)
        details = getattr(self.delivery, "tool_details", None)
        if details is None:
            return
        from ..tools.output_authorization import accessed_hosts, request_scope_id
        hosts = list((accessed_hosts.get() or {}).values())
        scope = request_scope_id.get()
        if scope:
            hosts.append({"scope": scope})
        details.record(request_id=message.request_id, invocation_id=block.id,
            owner=message.owner_id, conversation_id=message.conversation_id,
            tool=block.name, arguments=arguments, delivered_output=delivered_output,
            hosts=tuple(hosts))

    def fetch_request(self, conversation_id, request_id):
        row = self.get_request(request_id)
        if row is None or row["conversation_id"] != conversation_id:
            from ..discord.turn_resume import ConversationMessageNotFound
            raise ConversationMessageNotFound("Original request not found")
        self.conversations.get(conversation_id)
        from .delivery import LocalDestination, RequestContext
        destination = LocalDestination(RequestContext(conversation_id, request_id,
            row["generation"], row["owner"], row["message_id"]), self.delivery)
        # The name you set in Settings, read as the request runs: what Odin calls you.
        paths = getattr(self.authority, "paths", None)
        name = owner_display_name(getattr(paths, "config_dir", None))
        return EngineRequest(conversation_id, request_id, row["generation"], row["owner"],
                             name, row["message_id"], row["text"],
                             destination,
                             LocalAuthor(row["owner"], name), self._seal,
                             tuple(json.loads(row["attachments"])))

    def assert_request(self, message, *, allow_terminal=False):
        binding = _execution.get()
        if (not isinstance(message, EngineRequest) or message._seal is not self._seal
                or binding != (self, asyncio.current_task(), message)
                or not self.permissions.is_owner(message.owner_id)):
            raise PermissionError("The engine requires the current admitted request owner")
        row = self.binding(message.conversation_id, message.request_id, message.generation)
        allowed = {"running", "stop_requested"}
        if allow_terminal:
            allowed.update({"completed", "failed", "cancelled", "suspended", "interrupted"})
        if row is None or row["state"] not in allowed:
            raise PermissionError("The admitted request binding is no longer current")

    def assert_preserved_request(self, message):
        """Validate a fetched checkpoint source before an execution task exists."""
        if (not isinstance(message, EngineRequest) or message._seal is not self._seal
                or not self.permissions.is_owner(message.owner_id)):
            raise PermissionError("Preserved work requires its authenticated profile owner")
        row = self.binding(message.conversation_id, message.request_id, message.generation)
        if row is None or row["text"] != message.content or row["owner"] != message.owner_id:
            raise PermissionError("The preserved request binding is no longer current")

    def assert_delivery_context(self, context):
        # Native tool children inherit the admitted task context. They may post
        # artifacts, but may not grant themselves another execution identity.
        binding = _execution.get()
        if not binding or binding[0] is not self or binding[1].done():
            raise PermissionError("Delivery requires an active admitted task")
        message = binding[2]
        if context != message.request_context:
            raise PermissionError("Foreign request delivery context")
        if (self.is_background(message)
                and self._background_active.get(message.request_id) is not binding[1]):
            raise PermissionError("Background publication task has retired")
        row = self.binding(context.conversation_id, context.request_id, context.generation)
        if row is None or row["owner"] != context.owner_id:
            raise PermissionError("Request delivery binding is no longer current")
        if not self.permissions.is_owner(context.owner_id):
            raise PermissionError("Authenticated profile owner required")

    def assert_bound_request(self, message):
        """Read/publication authority for retained runner-owned tool children."""
        if not isinstance(message, EngineRequest) or message._seal is not self._seal:
            raise PermissionError("Untrusted request envelope")
        binding = _execution.get()
        if not binding or binding[2] is not message:
            raise PermissionError("Foreign request binding")
        if message.request_id in self._background_finalizing:
            raise PermissionError("Background producer delivery has finished")
        self.assert_delivery_context(message.request_context)

    def _seed_session_context(self, message):
        sessions = getattr(self.engine.deps, "sessions", None)
        if sessions is None:
            return
        cid = message.conversation_id
        epoch = self.conversations._row(cid)["context_position"]
        if self._session_epochs.get(cid) == epoch:
            return
        # Seed once per execution lineage, preserving retained compaction. Use
        # today's context, not this input's historical position: it may have
        # been queued before a reset. Exclude inputs not yet executed (including
        # this one, which EngineServices adds with processed attachments).
        excluded = {message.request_id} | {row[0] for row in self.store.connection.execute(
            "SELECT request_id FROM desktop_requests WHERE conversation_id=? AND state='queued'",
            (cid,))}
        history = [item for item in self.transcript.model_context(cid)
                   if item.get("request_id") not in excluded]
        sessions.reset(cid)
        self.engine.deps.channel_state.recent_actions.pop(cid, None)
        for item in history:
            sessions.add_message(cid, item["role"], item["text"], user_id=message.owner_id)
        self._session_epochs[cid] = epoch

    def _fence_settled_context(self, message):
        """Retire old cache only after runner, handoff and accounting settle.

        Resetting SessionManager mid-turn would make handoff/history and result
        accounting create a new session with old writes. The durable transcript
        fence takes effect immediately; keep the admitted cache until settlement.
        """
        if self.context_is_current(message):
            return
        cid = message.conversation_id
        epoch = self.conversations._row(cid)["context_position"]
        sessions = getattr(self.engine.deps, "sessions", None)
        # A preserved old checkpoint can resume after newer turns. Its runner
        # owns its checkpoint messages, not today's compacted session cache.
        if self._session_epochs.get(cid) != epoch:
            if sessions is not None:
                sessions.reset(cid)
            self._session_epochs.pop(cid, None)
        self.engine.deps.channel_state.recent_actions.pop(cid, None)

    def context_is_current(self, message):
        """Internal accounting fence; request generations never change lineage."""
        row = self.store.connection.execute(
            "SELECT context_position FROM desktop_request_context WHERE request_id=?",
            (message.request_id,)).fetchone()
        return (row is None or row[0] ==
                self.conversations._row(message.conversation_id)["context_position"])

    async def fetch_message(self, conversation_id, request_id):
        message = self.fetch_request(conversation_id, request_id)
        self.assert_preserved_request(message)
        return message

    async def admit_turn(self, message, *, system_prompt, tools, session_snapshot):
        self.assert_request(message)
        handle = await self._admit_turn(message, system_prompt=system_prompt, tools=tools,
                                        session_snapshot=session_snapshot)
        # Its execution reads the handle's cancellation when no ledger records the outcome.
        self._turn_handles[(message.request_id, message.generation)] = handle
        return handle

    async def _admit_turn(self, message, *, system_prompt, tools, session_snapshot):
        store = self.engine.deps.turn_store
        handle = TurnDurability.disabled()
        if store is None:
            return handle
        handle.blocked = "admission_error"
        if not store.available:
            return handle
        def digest(text):
            return hashlib.sha256(text.encode("utf-8")).hexdigest()
        lease, disposition = await asyncio.to_thread(
            store.admit_turn_sync, message.turn_key, guild_id=None, user_id=message.owner_id,
            content_digest=compute_content_digest(message.content), code_version=product_version(),
            prompt_policy_hash=digest(system_prompt),
            tool_catalog_hash=digest(",".join(sorted(
                tool.get("name", "") for tool in (tools or [])))),
            session_snapshot=session_snapshot)
        if lease is None:
            handle.blocked = ("admission_error" if disposition == "store_unavailable"
                              else disposition)
            return handle
        with self.store.transaction() as db:
            db.execute("UPDATE desktop_requests SET ledger_generation=? WHERE request_id=? "
                       "AND generation=?",
                       (lease.generation, message.request_id, message.generation))
        handle = TurnDurability(store, lease)
        handle._start_heartbeats()
        return handle

    async def after_commit(self):
        if self._closed:
            return
        for row in self.store.connection.execute(
                "SELECT DISTINCT conversation_id FROM desktop_requests WHERE state='queued'"):
            cid = row[0]
            task = self._workers.get(cid)
            if task is None or task.done():
                task = asyncio.create_task(self._drain(cid), name=f"desktop-request:{cid}")
                self._workers[cid] = task
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    async def _drain(self, cid):
        # Authentication follows persisted profile identity, never a connected
        # window. Reconnecting cannot replace or remove the destination.
        owner = self.authority.authenticate_local(peer_uid=self.authority.owner_uid)
        token = self.permissions.set_request_owner(owner)
        try:
            async with self.engine.deps.channel_state.lock_for(cid):
                while not self._closed:
                    row = self.store.connection.execute(
                        "SELECT * FROM desktop_requests WHERE conversation_id=? AND state='queued' "
                        "ORDER BY created_at,request_id LIMIT 1", (cid,)).fetchone()
                    if row is None:
                        return
                    with self.store.transaction() as db:
                        active = db.execute(
                            "SELECT 1 FROM desktop_requests WHERE conversation_id=? "
                            "AND state IN ('running','stop_requested') AND request_id NOT IN "
                            "(SELECT request_id FROM desktop_background_requests)",
                            (cid,)).fetchone()
                        if active:
                            return
                        db.execute("UPDATE desktop_requests SET state='running',started_at=? "
                                   "WHERE request_id=? AND state='queued'",
                                   (now(), row["request_id"]))
                        db.execute("INSERT OR IGNORE INTO desktop_request_context VALUES (?,?,?)",
                                   (row["request_id"], cid,
                                    self.conversations._row(cid)["context_position"]))
                        self.events.append("request.started",
                                           {"kind": "request", "id": row["request_id"]},
                                           {"conversation_id": cid, "request_id": row["request_id"],
                                            "generation": row["generation"]})
                    await self._execute(self.fetch_request(cid, row["request_id"]))
        finally:
            self.permissions.reset_request_owner(token)

    async def _execute(self, message, st=None):
        from ..discord.attachments import pin_workspaces

        token = _execution.set((self, asyncio.current_task(), message))
        failure_notice = False
        computer_ticket = None
        # The engine's own outcome, fixed before publication: only a completed
        # execution keeps a turn-end computer pause (see leave_request below).
        execution_outcome = None
        computer = getattr(self, "computer_foreground", None)
        # The request's saved attachments stay until its turn ends: a cleanup
        # pass (another reply, the housekeeping timer) with a short retention
        # must never remove a file the turn is reading.
        workspace = pin_workspaces(message.conversation_id, [message.request_id])
        workspace.__enter__()
        # Each audio attachment's receipt; delivery marks it in place during the turn, so it
        # is settled once the request has, whatever the outcome (_settle_audio_receipts).
        audio_receipts = []
        channel_state = self.engine.deps.channel_state
        bound = False
        try:
            self.assert_request(message)
            if computer is not None:
                computer_ticket = computer.enter_request(message)
            failure_notice = True
            # 1.11.0: bound for cancellation from the start of its execution, before its
            # attachments are prepared (an audio worker can take a while). A stop meanwhile
            # reaches this request and ends the preparation, and the runner's own binding keeps
            # it (DesktopChannelState), so the turn stops before any provider call.
            stopping = channel_state.set_active_request(
                message.conversation_id, message.request_id, asyncio.Event())
            bound = True
            if st is None:
                self._seed_session_context(message)
            images = []  # the request's media blocks, images and audio, in attachment order
            content = message.content
            if st is None and self.attachments is not None and message.attachments:
                from ..discord.intake_pipeline import _voice_only_failure

                preparing = asyncio.ensure_future(self._prepare_attachments(message))
                stop_seen = asyncio.ensure_future(stopping.wait())
                try:
                    await asyncio.wait({preparing, stop_seen},
                                       return_when=asyncio.FIRST_COMPLETED)
                finally:
                    stop_seen.cancel()
                    if not preparing.done():
                        # Stopped (or this execution cancelled): the preparation's audio worker
                        # is stopped and waited for, and nothing it prepared is used.
                        preparing.cancel()
                        await asyncio.gather(preparing, return_exceptions=True)
                stopped = preparing.cancelled() or stopping.is_set()
                prepared = None
                if not preparing.cancelled():
                    if preparing.exception() is None:
                        prepared = preparing.result()
                    elif not stopped:
                        preparing.result()  # the preparation failed; a stop would win over it
                if prepared is not None:
                    text_parts, media, receipts, voice_failures, retained_content, count = prepared
                    # Prepared audio settles with the request, stopped or not: never heard.
                    audio_receipts.extend(receipts)
                if prepared is not None and not stopped:
                    images.extend(media)
                    content += "\n\n".join(text_parts)
                    # Odin's voice-message rule: when every attachment was a voice note and none
                    # could be heard, there is nothing to act on; say so instead of running a turn.
                    audio_error = _voice_only_failure(message.content, count, voice_failures)
                    if audio_error:
                        self._finish(message, "failed")
                        failure_notice = False  # this error is the request's one notice
                        await self.delivery.send(message, audio_error)
                        return
                    if retained_content:
                        # As Odin's intake: contents too large to retain (the per-result
                        # quota) never fail the turn; the model keeps the inline preview.
                        try:
                            manifest = self.engine.deps.tool_executor.retain_attachments(
                                retained_content, tool_name="get_tool_output",
                                user_id=message.owner_id, channel_id=message.conversation_id)
                        except Exception:
                            from ..odin_log import get_logger

                            get_logger("desktop.requests").exception(
                                "Attachment output retention failed")
                            content += ("\n[Full-content output retrieval unavailable; "
                                        "no cursor was issued.]")
                        else:
                            content += ("\n[Full attachment contents in labelled source order.]\n"
                                        + canonical_json(manifest))
            result = (await self.engine.runner.run_resumed(st) if st is not None
                      else await self.engine.run(message, content=content, image_blocks=images))
            # A returned result owns its existing guarded reply. Publication or
            # accounting failures must not add a contradictory execution notice.
            failure_notice = False
            ledger = self.engine.deps.turn_store
            status = ledger.turn_status_sync(message.turn_key) if ledger is not None else None
            # Without a ledger status (durability off or not admitted), the turn's own handle
            # says whether it was stopped; a stopped turn is never completed.
            handle = (st.durability if st is not None else
                      self._turn_handles.get((message.request_id, message.generation)))
            stopped = status is None and bool(getattr(handle, "cancelled", False))
            outcome = ("suspended" if status == TurnStatus.SUSPENDED else
                       "cancelled" if status == TurnStatus.TERMINAL_CANCELLED or stopped else
                       "failed" if result[2] else "completed")
            # Publication and session-cache failure cannot erase a completed
            # effect or reopen its execution identity.
            self._finish(message, outcome)
            # Latched only once the terminal outcome is committed, and before any
            # publication: a failed terminal write leaves the request failed.
            execution_outcome = outcome
            text, _sent, is_error, _tools, _handoff = result
            text = scrub_response_secrets(text)
            from .delivery import RequestContext
            context = RequestContext(message.conversation_id, message.request_id,
                                     message.generation,
                                     message.owner_id, message.message_id)
            guarded = self.delivery.guarded_reply(context, text)
            if outcome == "suspended":
                await self.delivery.send_reply(context, text, guarded=guarded, consume_staged=False)
            else:
                await self.delivery.send_reply(context, text, guarded=guarded)
            await self.engine.record_result(message, result)
        except asyncio.CancelledError:
            self._finish(message, "interrupted")
            raise
        except Exception as error:
            # D17: Odin explains pre-reply failures in the conversation. This is
            # typed core provenance, never an invented model reply or an effect retry.
            self._finish(message, "failed")
            from ..odin_log import get_logger
            get_logger("desktop.requests").error("Admitted request failed: %s",
                                                 type(error).__name__)
            if failure_notice:
                text = ("No LLM provider available. Please try again later."
                        if isinstance(error, NoLLMProviderError) else
                        f"Tool execution timed out: {format_user_facing_error(error)}"
                        if isinstance(error, TimeoutError) else
                        f"Tool execution failed: {format_user_facing_error(error)}")
                try:
                    await self.delivery.send(message, text)
                except Exception as publication_error:
                    # Keep the terminal request fenced even if its notice cannot
                    # be stored or published. Never retry the runner to repair it.
                    get_logger("desktop.requests").error(
                        "Request failure notice could not be published: %s",
                        type(publication_error).__name__)
        finally:
            self._turn_handles.pop((message.request_id, message.generation), None)
            if bound:
                # The runner clears its own binding when its turn ends; an execution that ended
                # before or without it (a refusal, a failure) clears this one, if still its own.
                channel_state.clear_active_request(message.conversation_id, message.request_id)
            try:
                self._settle_audio_receipts(message, audio_receipts, st, execution_outcome)
            except Exception:
                from ..odin_log import get_logger

                get_logger("desktop.requests").exception("Audio receipts could not be published")
            try:
                if computer_ticket is not None:
                    # A failed or cancelled handoff after the runner's clean end
                    # stops the task; failing to publish a committed reply does not.
                    await computer.leave_request(
                        computer_ticket, completed=execution_outcome == "completed")
            finally:
                try:
                    self._fence_settled_context(message)
                finally:
                    try:
                        _execution.reset(token)
                    finally:
                        workspace.__exit__(None, None, None)

    async def _prepare_attachments(self, message):
        """The request's attachments for its turn, one at a time (each has its own knowledge
        choice): (inline text parts, media blocks, audio receipts, voice-note failures, retained
        contents, attachment count)."""
        from ..audio import enabled_async
        from ..discord.attachments import (
            AttachmentIntent,
            AttachmentProcessor,
            ChatAudioIntake,
            infer_attachment_intent,
        )
        from ..tools.output_authorization import request_scope_id
        from .audio_intake import as_audio
        streams = self.attachments.streams_for_request(message.conversation_id, message.request_id)
        cfg = self.engine.deps.get_config().attachments
        processor = AttachmentProcessor(
            temp_dir=cfg.temp_directory, inline_max_bytes=cfg.inline_text_max_bytes,
            preview_max_chars=cfg.preview_max_chars, large_preview_chars=cfg.large_preview_chars,
            archive_max_bytes=cfg.archive_max_bytes, archive_max_files=cfg.archive_max_files,
            archive_extract_max_bytes=cfg.archive_extract_max_bytes,
            archive_preview_total_chars=cfg.archive_preview_total_chars,
            archive_preview_file_max_bytes=cfg.archive_preview_file_max_bytes,
            image_max_bytes=cfg.image_max_bytes, pdf_max_bytes=cfg.pdf_max_bytes,
            retention_hours=cfg.retention_hours)
        inferred_intent = infer_attachment_intent(message.content, None)
        # Odin 4.33.0: the serving provider gates listening; provenance is pinned to the durable
        # question id, as Odin's chat pins it.
        audio_on = await enabled_async(self.engine.deps.llm_gateway.active_client)
        text_parts, media, receipts, voice_failures, retained = [], [], [], [], []
        described = list(message.attachments or ())
        for index, (stream, add) in enumerate(streams):
            # The explicit recording intent stored at submission, in adoption order; anything
            # that does not line up is ordinary evidence, never a voice note.
            entry = described[index] if index < len(described) else {}
            voice = (isinstance(entry, dict) and entry.get("voice_note") is True
                     and entry.get("name") == stream.filename)
            if audio_on and not voice:
                # 1.11.0: a picked WebM or MP4 that holds only audio is heard as audio.
                stream = await as_audio(stream)
            # The checkbox is the same explicit request as Odin's text inference, scoped to
            # this attachment. The processor owns the existing model note; ingestion remains
            # a model tool.
            intent = AttachmentIntent.INGEST_KNOWLEDGE if add else inferred_intent
            processed = await processor.process(
                [stream], conversation_id=message.conversation_id,
                request_id=message.request_id, intent=intent,
                audio=ChatAudioIntake(
                    enabled=audio_on, user_id=message.owner_id,
                    credential=request_scope_id.get(), source_message_id=message.message_id,
                    caption=message.content, voice=voice),
                # Its position in the message: the clip, the model's receipt and the app's label
                # all name the same attachment.
                first_index=index)
            if processed.inline_text:
                text_parts.append(processed.inline_text)
            media.extend(processed.media_blocks)
            receipts.extend(processed.audio_receipts)
            if voice:
                voice_failures.extend(processed.audio_failures.values())
            for attachment in processed.retained_content:
                retained.append(replace(attachment, content_index=len(retained)))
        return text_parts, media, receipts, voice_failures, retained, len(streams)

    def _settle_audio_receipts(self, message, receipts, st, outcome) -> None:
        """Each audio attachment's status (sent, deferred, unknown or unavailable), metadata
        only: the app shows it on the attachment while it runs. Listener text never leaves the
        engine. A send whose outcome the transport could not confirm is unknown, never "not heard"
        (it is not sent again either).

        A suspended request's audio is neither heard yet nor known not to be: nothing is
        published, and its receipts are held until a later generation settles the request. A
        resumed generation reprojects each held piece its restored audio carries, matched by the
        evidence key, which survives the checkpoint; nothing is replayed to get a receipt.
        Resumed after a restart, its receipts come from the restored audio itself."""
        rid = message.request_id
        if st is None:
            entries = []
            for receipt in receipts:
                item = receipt.item
                entry = (receipt.public(), item.key if item is not None else "",
                         # Where listening continues, should this or a later generation deliver it.
                         item.prepared.end_s if item is not None and item.prepared.deferred
                         else None)
                if item is not None:
                    _project(entry, item)
                entries.append(entry)
        else:
            restored = _audio_evidence(st.messages)
            entries = self._held_receipts.pop(rid, None)
            if entries is None:
                entries = self._restored_receipts(message, restored)
            for entry in entries:
                evidence = restored.get(entry[1]) if entry[1] else None
                if evidence is not None:
                    _project(entry, evidence)
        if not entries:
            return
        if outcome == "suspended":
            self._held_receipts[rid] = entries
            while len(self._held_receipts) > _HELD_RECEIPTS:
                self._held_receipts.pop(next(iter(self._held_receipts)))
            return
        self.events.append(
            "request.audio_receipts", {"kind": "request", "id": rid},
            {"conversation_id": message.conversation_id, "request_id": rid,
             "message_id": message.message_id, "receipts": [item for item, _, _ in entries]})

    @staticmethod
    def _restored_receipts(message, restored):
        """A resumed request's receipts when its first generation's are not held (the core
        restarted meanwhile): one for each restored piece of its own attachments, which Odin's
        receipt names by message and position. A restored part is prepared to exactly its
        original range, so where listening continues comes from the original receipt."""
        from ..audio import display_label
        from ..discord.attachments import AudioAttachmentReceipt

        names = [entry.get("name", "") if isinstance(entry, dict) else ""
                 for entry in message.attachments or ()]
        found = []
        for key, evidence in restored.items():
            match = _ORIGINAL_AUDIO.search(evidence.receipt)
            if match is None or match["message"] != display_label(message.message_id):
                continue
            index = int(match["item"])
            name = names[index] if index < len(names) else ""
            continued = _CONTINUES.search(evidence.receipt)
            item = AudioAttachmentReceipt(index, name, item=evidence).public()
            # A text-only restore knows only the range it covered; the recording's own length
            # is in the original receipt.
            total = _TOTAL.search(evidence.receipt)
            if total is not None and "duration_s" in item:
                item["duration_s"] = float(total["total"])
            found.append((index, item, key, float(continued["start"]) if continued else None))
        return [(item, key, next_start) for _, item, key, next_start in sorted(
            found, key=lambda entry: entry[0])]

    def _finish(self, message, outcome):
        self._retry_at.pop((message.request_id, message.generation), None)
        with self.store.transaction() as db:
            row = self.binding(message.conversation_id, message.request_id, message.generation)
            if row is None:
                return
            if row["state"] not in ("running", "stop_requested"):
                return
            unknown = json.loads(row["unknown_effects"])
            ledger = self.engine.deps.turn_store
            # A dead store may refuse before obtaining a ledger lease. There
            # are no admitted effects to project in that case. If a lease did
            # exist, preserve fail-closed projection instead of losing unknowns.
            if ledger is not None and (ledger.available or row["ledger_generation"] is not None):
                # This projection is complete for the bound request, unlike
                # the deliberately bounded diagnostics observer. Terminal
                # unknown effects cannot disappear behind its page limit.
                with ledger._write_lock:
                    connection = ledger._require()
                    operations = connection.execute("""SELECT tool_call_id,tool_name,state,
                        effect_class,generation_seq FROM operations
                        WHERE source=? AND channel_id=? AND message_id=?
                        AND state IN ('OUTCOME_UNKNOWN','MANUAL_RESOLUTION_REQUIRED',
                                      'RUNNING','PREPARED')
                        ORDER BY generation_seq,tool_call_id""",
                        ("conversation", message.conversation_id, message.request_id)).fetchall()
                    from ..tools.effect_classifier import ToolEffectClass
                    columns = ("tool_call_id", "tool_name", "state", "effect_class",
                               "generation_seq")
                    unknown = [dict(zip(columns, op, strict=True)) for op in operations
                               if op[3] != ToolEffectClass.EFFECT_FREE_OBSERVATION]
            db.execute("UPDATE desktop_requests SET state=?,ended_at=?,unknown_effects=? "
                       "WHERE request_id=? AND generation=?",
                       (outcome, now(), canonical_json(unknown), message.request_id,
                        message.generation))
            self.events.append("request." + outcome, {"kind": "request", "id": message.request_id},
                               {"conversation_id": message.conversation_id,
                                "request_id": message.request_id, "generation": message.generation,
                                "unknown_effects": len(unknown)})

    async def launch_auto_resume(self, st, original, preserved):
        """Promote a rebuilt checkpoint under the manager's channel lock.

        The caller retains the lease unless this returns True. Admission is
        synchronous through scheduling, so a queued newer input cannot slip
        between the busy check and generation transition.
        """
        self.assert_preserved_request(original)
        cid, rid = original.conversation_id, original.request_id
        with self.store.transaction() as db:
            row = self.binding(cid, rid, original.generation)
            busy = db.execute("""SELECT 1 FROM desktop_requests WHERE conversation_id=?
                AND state IN ('queued','running','stop_requested')
                AND request_id NOT IN (SELECT request_id FROM desktop_background_requests)
                LIMIT 1""", (cid,)).fetchone()
            if (self._closed or not row or row["state"] != "suspended" or busy
                    or not self.context_is_current(original)
                    or row["ledger_generation"] != preserved["generation"]
                    or json.loads(row["unknown_effects"])):
                return False
            generation = row["generation"] + 1
            db.execute("""UPDATE desktop_requests SET generation=?,state='running',
                started_at=?,ended_at=NULL,ledger_generation=?
                WHERE request_id=? AND generation=?""",
                       (generation, now(), st.durability.lease.generation, rid, row["generation"]))
            self.events.append("request.started", {"kind": "request", "id": rid},
                               {"conversation_id": cid, "request_id": rid,
                                "generation": generation})
        try:
            await self.launch_resume(self.get_request(rid), st)
        except BaseException:
            # The manager releases the acquired lease. Preserve the admitted
            # generation for explicit recovery, never a running phantom.
            self._finish(self.fetch_request(cid, rid), "interrupted")
            raise
        return True

    async def launch_resume(self, row, st):
        message = self.fetch_request(row["conversation_id"], row["request_id"])
        st.message = message
        async def resumed():
            owner = self.authority.authenticate_local(peer_uid=self.authority.owner_uid)
            token = self.permissions.set_request_owner(owner)
            try:
                async with self.engine.deps.channel_state.lock_for(message.conversation_id):
                    await self._execute(message, st)
            finally:
                self.permissions.reset_request_owner(token)
                await self.after_commit()
        task = asyncio.create_task(resumed(), name=f"desktop-resume:{message.request_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def close(self):
        self._closed = True
        for row in self.store.connection.execute(
                "SELECT DISTINCT conversation_id FROM desktop_requests "
                "WHERE state IN ('running','stop_requested')"):
            cid = row[0]
            self.engine.deps.channel_state.request_stop(cid)
        tasks = list(self._tasks)
        if tasks:
            _done, pending = await asyncio.wait(tasks, timeout=5)
            for task in pending:
                task.cancel()
            if pending:
                _done, pending = await asyncio.wait(pending, timeout=5)
            if pending:
                # A task can suppress cancellation while an effect settles.
                # Keep storage and profile ownership; teardown is not complete.
                raise RuntimeError("Request shutdown incomplete: execution is still settling")

    def delete_conversation(self, conversation_id):
        """Erase request content while preserving admitted identity tombstones."""
        active = self.store.connection.execute(
            "SELECT 1 FROM desktop_requests WHERE conversation_id=? "
            "AND state IN ('admitted','running','stop_requested')", (conversation_id,)).fetchone()
        if active:
            raise ConversationError("busy", "Conversation has active background work",
                                    "not_dispatched")
        self.store.connection.execute("UPDATE desktop_requests SET text='',attachments='[]' "
                                      "WHERE conversation_id=?", (conversation_id,))
