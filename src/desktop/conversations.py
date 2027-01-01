"""Conversation domain state shares the command/event journal's transactions."""
from __future__ import annotations

import json
import re
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from ..llm.secret_scrubber import iter_secret_spans
from .commands import JournalStore, canonical_json, response_error
from .events import EventJournal

DOMAIN_SCHEMA = {
    "desktop_conversations": {"id", "record", "context_position", "read_position"},
    "desktop_messages": {"position", "message_id", "conversation_id", "role", "text",
                         "created_at", "record"},
    "desktop_inheritance": {"conversation_id", "ordinal", "record"},
    "desktop_request_context": {"request_id", "conversation_id", "context_position"},
}


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


_SENSITIVE = re.compile(
    r"\b(?:passwords?|passwd|pwd|passphrases?|secrets?|tokens?|credentials?|bearer|auth|"
    r"authorization|keys?|apikey|pin|otp|passcode|cookie|mnemonic|seed|recovery|login|"
    r"pass phrase|kennwort|passwort|geheimnis|schlüssel|commands?|execute|run|shell|sudo|"
    r"bash|powershell|cmd|curl|wget|ssh|kubectl|systemctl|echo|chmod|chown|git|docker ps|"
    r"make (?:install|test|build|clean|all)|npm|pip|npx|whoami|ipconfig)\b", re.I)
_PROMPT = re.compile(
    r"^(?:(?:hi|hey|hello)(?: odin)?[,.! ]+)?(?:please )?(?:(?:can|could|would) you )?"
    r"(?:please )?(?:help me (?:with )?)?", re.I)
_REQUEST = re.compile(
    r"^(?:please |(?:can|could|would) you |help me |bitte |(?:kannst|könntest) du )", re.I)
_GERMAN_PROMPT = re.compile(
    r"^(?:(?:kannst|könntest) du (?:mir )?(?:bitte )?|bitte )", re.I)
_GREETING = re.compile(
    r"(?:hi|hey|hello|hallo)(?: odin)?|(?:(?:can|could|would) you )?(?:please )?help me", re.I)
_DEFAULT_TITLES = {"Chat", "New chat"}
_POWERSHELL_VERB = re.compile(
    r"\b(?:get|set|new|remove|invoke|start|stop|write|read|select)-[a-z]", re.I)
_COMMAND_START = re.compile(
    r"(?:docker|python|node|yarn|apt|cat|rm|ls|cp|mv|cd|dir|del|sh|ps|kill|ping|grep|find|"
    r"mkdir|export|printf|net|sc|ip|brew|service|type|touch|tar|bash)(?:\s|$)", re.I)
_NOT_PROSE = re.compile(
    # A dot touching a letter suggests a hostname or filename. A single decimal
    # point is fine, but not a chain of dotted numbers or a command-line switch.
    r"[^\W\d]\.\w|\w\.[^\W\d]|\d\.\d+\.\d|(?<!\w)-|-(?!\w)|"
    r"\b(?:code|verification|pass|cvv)\b.{0,12}\d|\b\d{4}\b.{0,12}\bcode\b", re.I)


def _has_topic(text: str) -> bool:
    opener = text.strip()
    return bool(opener and not _GREETING.fullmatch(opener.rstrip(".,!?").strip()))


def _short_title(text: str) -> str | None:
    """Screen the whole composer input, then shorten only the requested subject."""
    if not text or len(text) > 32_000 or any(iter_secret_spans(text)):
        return None
    prose = " ".join(text.split())
    if _SENSITIVE.search(prose) or _POWERSHELL_VERB.search(prose) or _NOT_PROSE.search(prose):
        return None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if any(_COMMAND_START.match(line) for line in lines):
        return None
    # Allow percentages and spaced arithmetic in supporting text, not assignments,
    # phone numbers, command switches or arbitrary punctuation in a sidebar title.
    plain = re.sub(r"(?<=\d)%|(?<= )[+=](?= )", " ", prose)
    if any(not char.isalpha() and char not in "0123456789 ,.!?'’:-()“”\"" for char in plain):
        return None
    # Long pastes often put the actual request after several paragraphs of context.
    # Never skip ahead to another message or inspect the assistant's reply.
    if len(prose) > 512 and not _REQUEST.match(prose):
        prose = next((line for line in lines if _REQUEST.match(line)), prose)
    prose = " ".join(re.sub(r'[()“”"]', ' ', prose).split())
    prose = _GERMAN_PROMPT.sub("", _PROMPT.sub("", prose))
    subject = re.split(r"[?!:]|\.(?!\d)", prose, maxsplit=1)[0].strip(" ,")
    if sum(char.isdigit() for char in subject) > 4:
        return None
    words = subject.split()
    if (len(words) < 2 or not any(char.isalpha() for char in subject)
            or subject.lower() in {"help me", "thank you", "hello odin", "hi odin"}):
        return None
    if _COMMAND_START.match(subject):
        return None
    # Mixed case is normal for product names (ChatGPT, GitHub). Only inspect
    # words we would display here; the privacy checks above cover the whole input.
    words = words[:8]
    for word in words:
        if "+" in word or "=" in word:
            return None
        if len(word) > 20 or (word.isupper() and sum(c.isalpha() for c in word) > 6):
            return None
        if len(word) > 12 and not (word.islower() or word.istitle()):
            return None
    while len(" ".join(words)) > 52:
        words.pop()
    title = " ".join(words).rstrip(",")
    return title[:1].upper() + title[1:]


class ConversationError(ValueError):
    def __init__(self, code: str, message: str, disposition: str = "rejected") -> None:
        super().__init__(message)
        self.code, self.message, self.disposition = code, message, disposition

    def response(self) -> dict:
        return response_error(self.code, self.message, self.disposition)


def require_string(value: object, name: str) -> str:
    if type(value) is not str or not value:
        raise ConversationError("bad_request", f"Invalid or missing parameter: {name}")
    return value


@contextmanager
def domain_transaction(store: JournalStore):
    """Roll back refusals without poisoning a final command receipt transaction."""
    refused = None
    with store.transaction() as db:
        savepoint = "domain_" + uuid4().hex
        db.execute("SAVEPOINT " + savepoint)
        try:
            yield db
        except ConversationError as error:
            db.execute("ROLLBACK TO " + savepoint)
            refused = error
        finally:
            db.execute("RELEASE " + savepoint)
    if refused is not None:
        raise refused


class ConversationStore:
    """Request-state providers and deletion hooks execute inside the shared transaction.

    Providers expose snapshot(id) with running, queued, recent, unresolved, tools,
    controls. Hooks may update SQLite only; external file cleanup is post-commit.
    This is a storage seam, not a replacement request runner.
    """
    def __init__(self, store: JournalStore, events: EventJournal, *,
                 state_provider=None, delete_hooks=()) -> None:
        if events.store is not store:
            raise ValueError("Conversation and event journals must share storage")
        self.store, self.events = store, events
        self.state_provider = state_provider
        self.delete_hooks = tuple(delete_hooks)
        self.transcript = None
        with store.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_conversations (
                id TEXT PRIMARY KEY, record TEXT NOT NULL,
                context_position INTEGER NOT NULL DEFAULT 0,
                read_position INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_messages (
                position INTEGER PRIMARY KEY, message_id TEXT NOT NULL UNIQUE,
                conversation_id TEXT NOT NULL REFERENCES desktop_conversations(id)
                    ON DELETE CASCADE,
                role TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL,
                record TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_inheritance (
                conversation_id TEXT NOT NULL REFERENCES desktop_conversations(id)
                    ON DELETE CASCADE,
                ordinal INTEGER NOT NULL, record TEXT NOT NULL,
                PRIMARY KEY(conversation_id, ordinal))""")
            db.execute("CREATE INDEX IF NOT EXISTS desktop_messages_conversation "
                       "ON desktop_messages(conversation_id, position)")
            # Private execution lineage, never public message metadata.
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_request_context (
                request_id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL
                    REFERENCES desktop_conversations(id) ON DELETE CASCADE,
                context_position INTEGER NOT NULL)""")

    def _row(self, id: str):
        require_string(id, "id")
        row = self.store.connection.execute(
            "SELECT * FROM desktop_conversations WHERE id=?", (id,)).fetchone()
        if row is None:
            raise ConversationError("not_found", "Conversation not found")
        return row

    def _record(self, id: str) -> dict:
        return json.loads(self._row(id)["record"])

    @staticmethod
    def _public(record: dict) -> dict:
        return {key: value for key, value in record.items() if key != "_title_pending"}

    def get(self, id: str) -> dict:
        with domain_transaction(self.store):
            return self._public(self._record(id))

    def _write(self, record: dict) -> None:
        self.store.connection.execute("UPDATE desktop_conversations SET record=? WHERE id=?",
                                      (canonical_json(record), record["id"]))

    def _changed(self, record: dict, *, user_text: str | None = None) -> dict:
        if user_text is not None and record.get("_title_pending") and _has_topic(user_text):
            # Only a greeting or a textless upload defers the decision. A blocked
            # prompt consumes the opportunity, as does a manual rename in update().
            record.pop("_title_pending")
            record["title"] = _short_title(user_text) or record["title"]
        record["rev"] += 1
        record["updated_at"] = now()
        self._write(record)
        public = self._public(record)
        self.events.append("conversation.updated",
                           {"kind": "conversation", "id": record["id"], "rev": record["rev"]},
                           {"conversation": public})
        return public

    def state(self, id: str) -> dict:
        empty = {"running": None, "queued": [], "recent": [], "unresolved": [],
                 "tools": {}, "controls": []}
        if self.state_provider is None:
            return empty
        provider = self.state_provider
        state = provider.snapshot(id) if hasattr(provider, "snapshot") else provider(id)
        if type(state) is not dict or any(key not in state for key in empty):
            raise ValueError("Request state provider must supply the complete snapshot projection")
        return json.loads(canonical_json(state))

    @staticmethod
    def activity(state: dict) -> dict:
        def binding(value):
            return {key: value[key] for key in ("request_id", "generation")}
        return {"running": binding(state["running"]) if state["running"] else None,
                "queued": [binding(item) for item in state["queued"]]}

    def list(self) -> dict:
        with domain_transaction(self.store) as db:
            records = [self._public(json.loads(row[0])) for row in db.execute(
                "SELECT record FROM desktop_conversations")]
            records.sort(key=lambda item: (item["updated_at"], item["id"]))
            return {"items": [{**item, "activity": self.activity(self.state(item["id"]))}
                              for item in records], "watermark": self.events.high}

    @staticmethod
    def _title(value, fallback: str | None) -> str:
        """A title is one line of visible text of up to 200 characters.

        Control characters and line breaks become spaces; emoji joiners stay. A
        blank title falls back to ``fallback``, or is refused without one.
        """
        if type(value) is not str:
            raise ConversationError("bad_request", "Invalid parameter: title")
        text = "".join(" " if unicodedata.category(char) in {"Cc", "Zl", "Zp"} else char
                       for char in value).strip()
        if not text:
            if fallback is None:
                raise ConversationError("bad_request", "A conversation title can't be blank")
            text = fallback
        return text[:200]

    def create(self, title: str = "Chat", parent_id: str | None = None,
               from_message_id: str | None = None, *, temporary: bool = False) -> dict:
        if type(temporary) is not bool:
            raise ConversationError("bad_request", "Invalid parameter: temporary")
        title = self._title(title, "Chat")
        if parent_id is None and from_message_id is not None:
            raise ConversationError("bad_request", "from_message_id requires parent_id")
        with domain_transaction(self.store) as db:
            inherited, origin = [], None
            if parent_id is not None:
                parent = self.get(parent_id)
                if self.transcript is None:
                    raise RuntimeError("Transcript service is not connected")
                cutoff = self.transcript.cutoff(parent_id, from_message_id)
                inherited = self.transcript.model_context(parent_id, through_position=cutoff[0])
                origin = {"conversation_id": parent_id, "message_id": cutoff[1],
                          "title": parent["title"]}
            record = {"id": "c_" + uuid4().hex, "title": title,
                      "rev": 1, "parent_id": parent_id, "inherited_from": origin,
                      "updated_at": now(), "unread": 0, "archived": False}
            if temporary:
                record["temporary"] = True
            # Only newly created defaults opt in. Never infer eligibility from a legacy
            # title or a manual rename back to the default.
            if title in _DEFAULT_TITLES:
                record["_title_pending"] = True
            db.execute("INSERT INTO desktop_conversations(id,record) VALUES (?,?)",
                       (record["id"], canonical_json(record)))
            record = self._public(record)
            for ordinal, message in enumerate(inherited):
                frozen = {key: message[key] for key in
                          ("id", "role", "text", "created_at", "attachments", "artifacts")
                          if key in message}
                frozen["inherited_from"] = message.get("inherited_from", {
                    "conversation_id": parent_id, "message_id": message["id"]})
                db.execute("INSERT INTO desktop_inheritance VALUES (?,?,?)",
                           (record["id"], ordinal, canonical_json(frozen)))
            self.events.append("conversation.created",
                               {"kind": "conversation", "id": record["id"], "rev": 1},
                               {"conversation": record})
            return {"conversation": record}

    def _revision(self, id: str, expected_rev: int) -> dict:
        if type(expected_rev) is not int or expected_rev < 1:
            raise ConversationError("bad_request", "Invalid or missing parameter: expected_rev")
        record = self._record(id)
        if expected_rev != record["rev"]:
            raise ConversationError("stale_binding", "Conversation changed since it was read",
                                    "stale_binding")
        return record

    def _opening_title(self, id: str) -> str:
        rows = self.store.connection.execute(
            "SELECT text FROM desktop_messages WHERE conversation_id=? AND role='user' "
            "ORDER BY position", (id,))
        opener = next((row[0] for row in rows if _has_topic(row[0])), None)
        title = _short_title(opener) if opener else None
        if not title or title in _DEFAULT_TITLES:
            raise ConversationError("bad_request", "Couldn't suggest a safe title from the "
                                    "opening message. Use Rename to choose one.")
        return title

    def update(self, id: str, expected_rev: int, **changes) -> dict:
        if "generate_title" in changes and (changes["generate_title"] is not True or len(changes) != 1):
            raise ConversationError("bad_request", "Generate title must be a separate action")
        if "title" in changes:
            changes["title"] = self._title(changes["title"], None)
        if "archived" in changes and type(changes["archived"]) is not bool:
            raise ConversationError("bad_request", "Invalid parameter: archived")
        if "temporary" in changes and changes["temporary"] is not False:
            raise ConversationError("bad_request", "Invalid parameter: temporary")
        with domain_transaction(self.store):
            record = self._revision(id, expected_rev)
            if "generate_title" in changes:
                if record["title"] not in _DEFAULT_TITLES:
                    raise ConversationError("bad_request", "This conversation already has a title")
                changes["title"] = self._opening_title(id)
            if "title" in changes:
                record.pop("_title_pending", None)
                record["title"] = changes["title"]
            if "archived" in changes:
                record["archived"] = changes["archived"]
            if "temporary" in changes:
                record["temporary"] = False
            return {"conversation": self._changed(record)}

    def _idle(self, id: str, *, temporary_only: bool = False) -> None:
        state = self.state(id)
        if state["running"] or state["queued"]:
            raise ConversationError("busy", "Conversation has active work",
                                    "not_dispatched")
        if temporary_only and (state["unresolved"] or state.get("has_suspended") or any(
                item["outcome"] == "suspended" for item in state["recent"])):
            raise ConversationError("busy", "Conversation has unresolved or suspended work",
                                    "not_dispatched")

    def delete(self, id: str, expected_rev: int, *, temporary_only: bool = False) -> dict:
        if type(temporary_only) is not bool:
            raise ConversationError("bad_request", "Invalid parameter: temporary_only")
        with domain_transaction(self.store) as db:
            record = self._revision(id, expected_rev)
            if temporary_only and record.get("temporary") is not True:
                raise ConversationError("stale_binding", "Conversation is not temporary",
                                        "stale_binding")
            self._idle(id, temporary_only=temporary_only)
            for hook in self.delete_hooks:
                hook(id)
            db.execute("DELETE FROM desktop_conversations WHERE id=?", (id,))
            self.events.append("conversation.deleted",
                               {"kind": "conversation", "id": id, "rev": record["rev"] + 1},
                               {"conversation_id": id})
            return {"disposition": "deleted"}

    def reset_context(self, id: str, expected_rev: int) -> dict:
        with domain_transaction(self.store) as db:
            record = self._revision(id, expected_rev)
            if self.transcript is None:
                raise RuntimeError("Transcript service is not connected")
            notice = self.transcript.commit(
                id, "notice", "Model context reset.", context_reset=True)
            position = self.transcript.position(id, notice["id"])
            db.execute("UPDATE desktop_conversations SET context_position=? WHERE id=?",
                       (position, id))
            return {"conversation": self.get(record["id"])}

    def mark_read(self, id: str, through_message_id: str) -> dict:
        with domain_transaction(self.store) as db:
            record = self._record(id)
            if self.transcript is None:
                raise RuntimeError("Transcript service is not connected")
            position = self.transcript.position(id, through_message_id)
            read = max(position, self._row(id)["read_position"])
            db.execute("UPDATE desktop_conversations SET read_position=? WHERE id=?", (read, id))
            record["unread"] = db.execute("""SELECT COUNT(*) FROM desktop_messages
                WHERE conversation_id=? AND position>? AND role='assistant'""",
                                          (id, read)).fetchone()[0]
            return {"conversation": self._changed(record)}

    def handle(self, method: str, params: dict) -> dict:
        if type(params) is not dict:
            raise ConversationError("bad_request", "Method params must be an object")
        if method == "conversations.list":
            return self.list()
        if method == "conversations.delete" and params.get("temporary_only", True) is not True:
            raise ConversationError("bad_request", "Invalid parameter: temporary_only")
        fields = {
            "conversations.create": (self.create,
                                     ("title", "parent_id", "from_message_id", "temporary"), ()),
            "conversations.update": (self.update,
                                     ("id", "expected_rev", "title", "archived", "temporary",
                                      "generate_title"),
                                     ("id", "expected_rev")),
            "conversations.delete": (self.delete, ("id", "expected_rev", "temporary_only"),
                                     ("id", "expected_rev")),
            "conversations.reset_context": (self.reset_context, ("id", "expected_rev"),
                                            ("id", "expected_rev")),
            "conversations.mark_read": (self.mark_read, ("id", "through_message_id"),
                                        ("id", "through_message_id")),
        }
        if method not in fields:
            raise ConversationError("bad_request", "Unknown conversation method")
        call, allowed, required = fields[method]
        if any(key not in params for key in required):
            raise ConversationError("bad_request", "Missing conversation parameter")
        return call(**{key: params[key] for key in allowed if key in params})
