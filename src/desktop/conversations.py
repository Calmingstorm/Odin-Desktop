"""Conversation domain state shares the command/event journal's transactions."""
from __future__ import annotations

import json
import re
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime
from urllib.parse import urlsplit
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


_DEFAULT_TITLES = {"Chat", "New chat"}
_TITLE_LIMIT = 48
_MARKERS = re.compile(r"^(?:(?:\d+[.)]|[-*]|#{1,6})\s+|>\s*)+")
_GREETING = re.compile(
    r"^(?:(?:hi|hey|hello|hallo|moin|servus|odin|good (?:morning|afternoon|evening)|"
    r"guten (?:morgen|tag|abend)|thanks|thank you|danke|vielen dank)(?:[\s,.!?:;]+|$))+", re.I)
_REQUEST = re.compile(
    r"^(?:(?:please|bitte|(?:can|could|would) you|(?:kannst|könntest) du(?: mir)?|"
    r"help me(?: with)?)[ ,:]+|"
    # "Question: ..." and "Bug: ..." name no topic by themselves.
    r"(?:(?:quick|short|another|one more|kurze|noch eine) )?(?:question|bug(?: report)?|issue|"
    r"problem|idea|task|todo|feature request|note|reminder|follow-?up|code|frage|fehler|aufgabe|"
    r"idee|notiz)(?::|,| [-–]) +)+", re.I)
_LINK = re.compile(
    r"(?:\b(?:[a-z][a-z0-9+.-]{0,24}://|www\.)|(?<![\w:/])//|"
    r"(?<![\w./-])(?:[\w-]{1,63}\.)+[a-z]{2,63}(?::\d+)?[/?#])\S+", re.I)
# Remove the entire key, including punctuation not covered by older sk- formats.
_KEY = re.compile(r"\b(?:sk-|github_pat_|glpat-)[a-zA-Z0-9_-]{16,}")
# Prose disclosures and short codes aren't necessarily structured credentials.
_DISCLOSURE = re.compile(
    r"\b(?:bearer |verify \d{4,}|\d{4,} code\b|"
    r"(?P<label>(?:\w{1,64}_)?(?:password|passwd|pwd|passphrase|passwort|kennwort|api[ _-]?key|"
    r"secret|token|authorization|pin|otp|code))\b)", re.I)
_PREDICATE = re.compile(
    r"(?: (?:for|on|in|für) .{1,96}?)? (?:is|ist) +([^ ]+)", re.I)
_PROSE = set(
    "wrong not expired invalid slow missing too still gone lost broken incorrect weak strong "
    "falsch nicht abgelaufen ungültig langsam zu noch weg verloren kaputt schwach stark".split())


def _before_disclosure(line: str) -> str:
    for match in _DISCLOSURE.finditer(line):
        label = match['label']
        if label and not line.startswith('--', max(0, match.start() - 2)):
            end = match.end()
            if predicate := _PREDICATE.match(line, end):
                if predicate[1].rstrip('.,!?:;').casefold() in _PROSE:
                    continue
            elif assignment := re.compile(r' *[:=] *([^ ]*)').match(line, end):
                if label.casefold() == 'code' and not any(c.isdigit() for c in assignment[1]):
                    continue
            elif word := re.compile(r' +([^ ]+)').match(line, end):
                value = word[1].rstrip('.,!?:;')
                if value.isalpha() and not any(c.isupper() for c in value[1:]):
                    continue
            else:
                continue
        return line[:match.start()].strip(' ,-')
    return line
_LOG = re.compile(
    r"^(?:Traceback \(|\[?\d{4}-\d\d-\d\d[T ]|\[?\d\d:\d\d:\d\d|"
    r"\[?(?:DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL)\b[:\] ]|\w+Error:)")
_CODE = re.compile(
    r"^(?:```|~~~|\$ |#!|[\[{]|(?:def|class|import|from \S+ import|const|let|function) \w|"
    r"\w+(?:\.\w+)*\(|\w+ *=|-----BEGIN )")
_TRAILING = set(
    "a an the and or but that to for of with from in at by on my your & "
    "der die das den dem des ein eine und oder mit für auf von zu im am dass".split())


def _site(match: re.Match) -> str:
    link = match.group()
    try:
        host = urlsplit(link if link.startswith("//") or "://" in link else "//" + link).hostname
    except ValueError:  # Even a malformed link must not prevent a message commit.
        return "link"
    return (host or "link").removeprefix("www.").rstrip(".,!;)")


def _title_phrase(subject: str, *, starts_with_site: bool) -> str:
    # Preserve dots inside filenames, hostnames and version numbers.
    subject = re.split(r"[.!?:;](?: |$)| (?:and|&) tell me\b", subject, maxsplit=1, flags=re.I)[0]
    subject = re.sub(r" (?:please|bitte)$", "", subject, flags=re.I)
    if len(subject) > _TITLE_LIMIT:
        # Keep paired comparisons ("between X and Y") together.
        boundary = r", | (?:that|but|dass|aber) "
        if not re.search(r"\b(?:between|zwischen)\b", subject, re.I):
            boundary += r"| (?:and|und|&) "
        subject = re.split(boundary, subject, maxsplit=1, flags=re.I)[0]
    if len(subject) > _TITLE_LIMIT:
        subject = subject[:_TITLE_LIMIT + 1].rpartition(" ")[0]
        # Drop a partial qualifier rather than ending on e.g. "on the remote".
        subject = re.sub(r" (?:on|in|at|with|for|auf|mit) (?:the |a |my )?\S+$", "", subject,
                         flags=re.I)
    words = subject.strip(" ,-–").split()
    while words and words[-1].casefold() in _TRAILING:
        words.pop()
    title = " ".join(words).rstrip(",")
    if not title:
        return "Pasted text"
    return title if starts_with_site else title[:1].upper() + title[1:]


def _short_title(text: str) -> str | None:
    """Choose the first topic, leaving greetings and textless uploads pending."""
    fallback = "Pasted text" if text.strip() else None
    for raw in text.splitlines():
        topic = _MARKERS.sub("", raw.strip())
        line = _GREETING.sub("", topic)
        if not line and topic:
            fallback = None
            continue
        if _LOG.match(line):
            return "Pasted log"
        if _CODE.match(line):
            return "Pasted code"
        if not any(char.isalpha() for char in line):
            continue
        # Remove whole links' private parts first, then scrub before cutting a key
        # in half or losing the quotes around a credential value.
        starts_with_site = _LINK.match(_REQUEST.sub("", line)) is not None
        line = _KEY.sub(" ", _LINK.sub(_site, line))
        pieces, cursor = [], 0
        for start, end in iter_secret_spans(line):
            pieces.append(line[cursor:start])
            cursor = end
        pieces.append(line[cursor:])
        line = " ".join(re.sub(r'[()“”"\x00-\x1f]', ' ', " ".join(pieces)).split())
        line = _before_disclosure(line)
        subject = _REQUEST.sub("", line) or line
        if not subject or subject.lower() in {"my", "mein", "your"}:
            return "Private message"
        return _title_phrase(subject, starts_with_site=starts_with_site)
    return fallback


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
        if user_text is not None and record.get("_title_pending"):
            # Older versions preserve unknown fields when renaming a chat.
            if record["title"] not in _DEFAULT_TITLES:
                record.pop("_title_pending")
            elif title := _short_title(user_text):
                record.pop("_title_pending")
                record["title"] = title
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
               from_message_id: str | None = None) -> dict:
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
        title = next(filter(None, (_short_title(row[0]) for row in rows)), None)
        if not title or title in _DEFAULT_TITLES:
            raise ConversationError("bad_request", "Couldn't suggest a safe title from the "
                                    "opening message. Use Rename to choose one.")
        return title

    def update(self, id: str, expected_rev: int, **changes) -> dict:
        if "generate_title" in changes and (
                changes["generate_title"] is not True or len(changes) != 1):
            raise ConversationError("bad_request", "Generate title must be a separate action")
        if "title" in changes:
            changes["title"] = self._title(changes["title"], None)
        if "archived" in changes and type(changes["archived"]) is not bool:
            raise ConversationError("bad_request", "Invalid parameter: archived")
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
            return {"conversation": self._changed(record)}

    def _idle(self, id: str) -> None:
        state = self.state(id)
        if state["running"] or state["queued"]:
            raise ConversationError("busy", "Conversation has active work",
                                    "not_dispatched")

    def delete(self, id: str, expected_rev: int) -> dict:
        with domain_transaction(self.store) as db:
            record = self._revision(id, expected_rev)
            self._idle(id)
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
        fields = {
            "conversations.create": (self.create, ("title", "parent_id", "from_message_id"), ()),
            "conversations.update": (self.update,
                                     ("id", "expected_rev", "title", "archived", "generate_title"),
                                     ("id", "expected_rev")),
            "conversations.delete": (self.delete, ("id", "expected_rev"), ("id", "expected_rev")),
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
