"""Durable projections of real work owners, and a ControlService backend.

This module never spawns a replacement or infers privilege from a destination.
Admission registers a manager generation before yielding to its execution task.
The composition root routes *all* mutation through ControlService; ``apply`` is
its authenticated backend, not an IPC endpoint. A signal is not settlement.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from ..llm.secret_scrubber import scrub_output_secrets
from ..tools.execution_outcome import ToolFailure, is_tool_failure
from ..web.api._agent_display import agent_display_policy
from .agent_thread import agent_preview, agent_thread
from .commands import canonical_json, response_error
from .protocol import MAX_FRAME

WORK_COLUMNS = {"kind", "id", "manager_generation", "record"}
KINDS = frozenset({"agent", "task", "workflow", "loop", "process", "schedule"})
TERMINAL = frozenset({"completed", "failed", "timeout", "killed", "cancelled",
                      "stopped", "error"})
# Finished records Work keeps per kind. Older ones, and those of deleted chats, go;
# a record whose outcome isn't confirmed stays until it settles.
KEEP_FINISHED = 50
# As Odin's kill_agent: a bounded wait for the jobs' report; their cleanup runs on.
KILL_JOB_REPORT_SECONDS = 10.0
# A native control Work can't route: another owner's work, or a live target it holds no record of.
UNAVAILABLE = "Error: bound work control is not available."


async def job_cleanup_evidence(cleanup) -> dict | None:
    """What stopping a killed agent's background jobs showed within a bounded wait.

    The cleanup belongs to the process registry: a reporting timeout, or a cancelled
    waiter, never cancels it. Registered jobs and starts still settling are reported
    separately; ``pending`` means the cleanup had not settled when the report was made.
    """
    if cleanup is None or not (cleanup.pids or cleanup.starts):
        return None
    outcome = await cleanup.wait(timeout=KILL_JOB_REPORT_SECONDS)
    if outcome is None:
        return {"state": "pending",
                "jobs": [{"pid": pid, "outcome": "pending"} for _gen, pid in cleanup.jobs],
                "starts": ["pending"] * cleanup.starts, "summary": cleanup.describe(None)}
    states = outcome.get("jobs", {})
    return {"state": "settled",
            "jobs": [{"pid": pid, "outcome": states.get(gen, "unknown")}
                     for gen, pid in cleanup.jobs],
            "starts": list(outcome.get("starts", [])), "summary": cleanup.describe(outcome)}


def _ended_unknown(record) -> bool:
    """Ended, with no live manager item, and an outcome nothing can establish any more."""
    return (record["state"] in {"unknown", "interrupted"}
            and record["settlement"].get("state") == "unknown")


def _get(item, key, default=None):
    return item.get(key, default) if isinstance(item, Mapping) else getattr(item, key, default)


def _retained_thread(thread):
    # 1.14.1 returns the complete work records in a single work.list frame.
    # Keep a quarter of that frame for the cards and other kinds of work.
    # Count wire bytes, not characters or the journal's ASCII-escaped JSON.
    def size(value):
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())

    limit = MAX_FRAME * 3 // (4 * KEEP_FINISHED)
    if size(thread) <= limit:
        return thread
    saved = dict(thread, partial=True, rows=[])
    if size(saved) > limit // 4:
        saved["goal"] = saved["goal"][:2000] + "… [shortened]"
    remaining = limit - size(saved)
    for row in reversed(thread["rows"]):
        if size(row) + 1 > remaining:
            if row["kind"] not in ("error", "result"):
                break
            row = dict(row, text=row["text"][:4000] + "… [shortened]")
        cost = size(row) + 1
        if cost > remaining:
            break
        saved["rows"].append(row)
        remaining -= cost
    saved["rows"].reverse()
    return saved


def _card(record):
    # A terminal thread shares the card's deletion/retention boundary, but is
    # never part of a list, a control binding or a replayable work.updated event.
    return {key: value for key, value in record.items() if key != "_thread"}


class WorkService:
    """Compose retained managers without copying their budget/control algorithms.

    ``requests`` is the real RequestService. ``controls`` is attached after
    construction to break the composition cycle. Schema owners must register
    WORK_COLUMNS as ``desktop_work`` before reopening a profile journal.
    """

    def __init__(self, store, events, *, authority, permissions, requests,
                 conversations, agents=None, tasks=None, loops=None, processes=None,
                 scheduler=None, display_config=None, controls=None):
        self.store, self.events = store, events
        self.authority, self.permissions = authority, permissions
        self.requests, self.conversations = requests, conversations
        self.agents, self.tasks, self.loops = agents, tasks, loops
        self.processes, self.scheduler = processes, scheduler
        self.display_config, self.controls = display_config, controls
        self.authorize_process = None
        # The webhook ingress's intake state, bound once it exists: a trigger
        # schedule's card says when incoming webhooks can't fire it.
        self.trigger_intake = None
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._watched: set[asyncio.Task] = set()
        with store.transaction() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS desktop_work (
                kind TEXT NOT NULL,id TEXT NOT NULL,manager_generation TEXT NOT NULL,
                record TEXT NOT NULL,PRIMARY KEY(kind,id,manager_generation))""")

    def _items(self, kind):
        if kind == "agent":
            return getattr(self.agents, "_agents", {})
        if kind in {"task", "workflow"}:
            return self.tasks if self.tasks is not None else {}
        if kind == "loop":
            return getattr(self.loops, "_loops", {})
        if kind == "process":
            return {str(k): v for k, v in getattr(self.processes, "_processes", {}).items()}
        if kind == "schedule":
            return {str(s["id"]): s for s in self.scheduler.list_all()} if self.scheduler else {}
        return {}

    def _generation(self, kind, item):
        if kind == "schedule":
            return str(_get(item, "_generation", _get(item, "created_at", "")))
        if kind == "process":
            return str(_get(item, "generation", ""))
        # These retained managers create a new metadata object at each admission.
        # Their creation time is immutable; iterations are NOT new work generations.
        return str(_get(item, "created_at", ""))

    def _owner_destination(self, kind, item):
        return (_get(item, "owner_id") if kind == "process" else _get(item, "requester_id"),
                _get(item, "origin_channel") if kind == "process" else
                _get(item, "conversation_id") if kind in {"task", "workflow"} else
                _get(item, "channel_id"))

    def register(self, kind: str, manager_id, message, *, parent_message=None) -> dict:
        """Admission-only hook. No caller-supplied owner or execution generation."""
        if parent_message is None:
            self.requests.assert_bound_request(message)
        else:
            self.requests.assert_bound_request(parent_message)
            self.requests.assert_preserved_request(message)
            if (message.owner_id, message.conversation_id) != (
                    parent_message.owner_id, parent_message.conversation_id):
                raise PermissionError("Background work cannot change its admission binding")
        if kind not in KINDS:
            raise ValueError("Unknown work kind")
        manager_id = str(manager_id)
        item = self._items(kind).get(manager_id)
        if item is None:
            raise ValueError("Manager work does not exist")
        owner, destination = self._owner_destination(kind, item)
        if (owner, destination) != (message.owner_id, message.conversation_id):
            raise PermissionError("Manager ownership differs from admitted request")
        self.conversations.get(destination)
        generation = self._generation(kind, item)
        if not generation:
            raise ValueError("Manager has no immutable generation")
        record = {"kind": kind, "id": str(uuid.uuid4()), "manager_id": manager_id,
                  "manager_generation": generation,
                  "run_id": message.request_id, "request_id": message.request_id,
                  "generation": message.generation, "owner_id": owner,
                  "conversation_id": destination, "started_at": _get(item, "created_at",
                      _get(item, "start_time")), "state": "admitted", "actions": [],
                  "settlement": {"state": "pending", "resource_release": "unproven"},
                  "detail": {}}
        with self.store.transaction() as connection:
            prior = connection.execute("SELECT record FROM desktop_work WHERE kind=? AND id=? "
                                       "AND manager_generation=?",
                                       (kind, manager_id, generation)).fetchone()
            if prior:
                old = json.loads(prior[0])
                for key in ("run_id", "generation", "owner_id", "conversation_id"):
                    if old[key] != record[key]:
                        raise ValueError("Work generation already has another binding")
                return _card(old)
            connection.execute("INSERT INTO desktop_work VALUES (?,?,?,?)",
                               (kind, manager_id, generation, canonical_json(record)))
        self._watch(item)
        if kind == "agent" and hasattr(item, "throttle_changed"):
            def publish_wait():
                row = self.store.connection.execute(
                    "SELECT record FROM desktop_work WHERE kind='agent' AND id=? "
                    "AND manager_generation=?", (manager_id, generation),
                ).fetchone()
                if row:
                    self.refresh(json.loads(row[0]))
            item.throttle_changed = publish_wait
        return self.refresh(record)

    def register_schedule(self, schedule: dict, *, current=None) -> dict:
        """Trusted scheduler-definition import, not renderer admission.

        Scheduled execution owns a separate ``run_binding``. A definition's
        immutable run ID is for its control identity, never a runnable request.
        ``current`` is a scheduler snapshot by ID that the caller already holds.
        """
        sid = str(schedule["id"])
        current = self._items("schedule") if current is None else current
        actual = current.get(sid)
        if actual is None or actual != schedule:
            raise ValueError("Schedule is not the manager's current definition")
        owner, destination = self._owner_destination("schedule", actual)
        if owner != self.authority.owner_id or not self.permissions.is_owner(owner):
            raise PermissionError("Schedule has no authenticated owner")
        self.conversations.get(destination)
        gen = self._generation("schedule", actual)
        if not gen:
            raise ValueError("Schedule has no immutable generation")
        with self.store.transaction() as connection:
            prior = connection.execute("SELECT record FROM desktop_work WHERE kind='schedule' "
                                       "AND id=? AND manager_generation=?", (sid, gen)).fetchone()
            if prior:
                record = json.loads(prior[0])
                if (record["owner_id"], record["conversation_id"]) != (owner, destination):
                    raise ValueError("Schedule generation destination changed")
                return self.refresh(record, current)
            record = {"kind": "schedule", "id": str(uuid.uuid4()), "manager_id": sid,
                      "manager_generation": gen,
                      "run_id": str(uuid.uuid4()), "request_id": None, "generation": 1,
                      "owner_id": owner, "conversation_id": destination,
                      "started_at": actual.get("created_at"), "state": "admitted",
                      "detail": {}, "actions": [], "settlement": {"state": "pending"}}
            connection.execute("INSERT INTO desktop_work VALUES ('schedule',?,?,?)",
                               (sid, gen, canonical_json(record)))
        return self.refresh(record, current)

    def sync_schedules(self) -> None:
        """Bring Work up to date with the scheduler after any change to its definitions.

        Odin can create, pause or delete a schedule from chat, which changes the
        scheduler without any Work call, so the core runs this after each scheduler
        publication. Owner definitions Work hasn't seen are imported, and every
        schedule record is refreshed, so a paused or deleted one shows at once. A
        definition that can't be imported now (its conversation is gone, its owner
        changed) stays out, as with any other import. One scheduler snapshot serves
        the whole pass, and each record is refreshed once.
        """
        if self.scheduler is None:
            return
        current = self._items("schedule")
        refreshed = set()
        for schedule in current.values():
            if schedule.get("requester_id") != self.authority.owner_id:
                continue
            try:
                record = self.register_schedule(schedule, current=current)
            except (PermissionError, ValueError):
                continue
            refreshed.add((record["manager_id"], record["manager_generation"]))
        with self.store.transaction() as connection:
            records = [json.loads(row[0]) for row in connection.execute(
                "SELECT record FROM desktop_work WHERE kind='schedule' "
                "ORDER BY id,manager_generation")]
        for record in records:
            if (record["manager_id"], record["manager_generation"]) not in refreshed:
                self.refresh(record, current)

    def _watch(self, item):
        task = _get(item, "_task", _get(item, "_asyncio_task", _get(item, "_exit_task")))
        # A finished task needs no watch: this refresh already projects its end. Its
        # done-callback would run at once and refresh again, which re-watched it: a
        # finished agent, task, loop or process kept the core busy forever.
        if task is not None and not task.done() and task not in self._watched:
            self._watched.add(task)
            def settled(done):
                self._watched.discard(done)
                # Storage failure leaves the previously durable pending state.
                # The next list/reconciliation reads actual managers again.
                try:
                    self.refresh_all()
                except Exception:
                    pass
            task.add_done_callback(settled)

    def _same(self, record, item):
        return (item is not None and self._generation(record["kind"], item) ==
                record["manager_generation"] and self._owner_destination(record["kind"], item) ==
                (record["owner_id"], record["conversation_id"]))

    def _project(self, record, item):
        kind = record["kind"]
        state = _get(item, "status", "unknown")
        task = _get(item, "_task", _get(item, "_asyncio_task"))
        pending = task is not None and not task.done()
        detail = {}
        actions = []
        settlement = {"state": "pending", "resource_release": "unproven"}
        if kind == "agent":
            detail = {key: _get(item, key) for key in (
                "parent_id", "root_id", "depth", "children_ids", "max_children", "max_depth",
                "max_iterations", "iteration_count", "max_lifetime", "iteration_timeout",
                "inbox_sequence", "last_consumed_sequence", "inbox_events")}
            # turn_id is inherited by nested agents; request_id is the distinct
            # background run, not the turn that the shortcut belongs to.
            detail.update(turn_id=_get(item, "turn_id"), phase=_get(item, "phase"),
                          ended_at=_get(item, "ended_at"),
                          tool_count=_get(item, "tool_execution_count", 0))
            # Keep the retained truthful per-axis provenance policy intact.
            detail.update(agent_display_policy(item, self.display_config))
            if state not in TERMINAL and _get(item, "retry_at") is not None:
                detail["retry_at"] = item.retry_at
            active_children = [a for aid in self.agents.get_descendants(record["manager_id"])
                               if (a := self._items("agent").get(aid)) is not None
                               and (_get(a, "status") not in TERMINAL or
                                    (_get(a, "_task") is not None and not a._task.done()))]
            detail["unsettled_descendants"] = [_get(a, "id") for a in active_children]
            if state not in TERMINAL or active_children:
                actions = ["cancel"]
            if state not in TERMINAL:
                actions.append("steer")
            pending = pending or bool(active_children)
        elif kind in {"task", "workflow"}:
            detail = {"current_step": item.current_step, "steps": len(item.steps),
                      "results": len(item.results), "progress": item.progress_text}
            if state == "running":
                actions = ["cancel"]
        elif kind == "loop":
            detail = {key: _get(item, key) for key in ("mode", "interval_seconds",
                      "max_iterations", "iteration_count", "stop_condition")}
            if state in {"completed", "error"} and _get(item, "end_notice"):
                detail["end_notice"] = item.end_notice
            if state == "running":
                actions = ["stop"]
        elif kind == "process":
            detail = {key: _get(item, key) for key in ("host", "exit_code", "containment",
                      "transport_unknown", "session_confirmed_empty", "termination_reason")}
            if not _get(item, "restored", False) and (
                    state == "running" or not item.session_confirmed_empty):
                actions = ["stop"]
            # macOS converges on its session, never proving it empty: a settled stop there
            # is best effort (the scope says so), not a confirmed release.
            released = ("best_effort" if item.containment == "session_best_effort"
                        else "confirmed")
            settlement = {"state": "settled" if item.session_confirmed_empty else "unknown",
                          "resource_release": released if item.session_confirmed_empty else
                          "unproven", "scope": item.containment}
        elif kind == "schedule":
            state = "paused" if item.get("paused") else "scheduled"
            detail = {key: item.get(key) for key in ("next_run", "last_run", "last_error",
                      "run_binding", "last_run_binding", "settlement", "inert_reason")}
            detail["revision"] = item.get("_revision", 0)
            if item.get("trigger"):
                detail["trigger"] = {key: item["trigger"].get(key)
                                     for key in ("source", "event", "repo")}
                intake = self.trigger_intake
                if callable(intake):
                    try:
                        detail["trigger_intake"] = intake()
                    except Exception:
                        pass
            # CAS-capable scheduler adapters alone can offer mutations. Never
            # advertise a race-prone legacy mutation as qualified.
            if getattr(self.scheduler, "desktop_control", None) is not None:
                actions = ["cancel", "resume" if item.get("paused") else "pause", "run_now"]
            settlement = {"state": "definition", "last_run": item.get("settlement")}
        if kind not in {"process", "schedule"} and state in TERMINAL and not pending:
            settlement = {"state": "settled", "resource_release": "manager_task_finished",
                          "remote_effects": "not_undone"}
        named = _get(item, "label", _get(item, "description",
                     _get(item, "goal", _get(item, "command", record["id"]))))
        title = scrub_output_secrets(str(named))[:1000]
        if kind == "process" and _get(item, "restored", False) and record.get("title"):
            # A process restored after a restart has no command (retention never stores
            # one); the title Work recorded from the live process still names it.
            title = record["title"]
        result = dict(record, state=state, detail=detail, actions=actions, title=title,
                      settlement=settlement)
        return result

    def refresh(self, record, items=None):
        """``items``: the record kind's manager items by ID, when the caller holds them."""
        item = (self._items(record["kind"]) if items is None else items).get(record["manager_id"])
        if self._same(record, item):
            result = self._project(record, item)
            self._watch(item)
        else:
            result = dict(record, actions=[])
            if record["kind"] == "agent" and "retry_at" in record["detail"]:
                result["detail"] = dict(record["detail"])
                result["detail"].pop("retry_at")
            if record["kind"] == "schedule":
                # Schedule records end only below; an ended or unconcluded one keeps its state.
                if item is None and self.scheduler is not None and record["state"] in {
                        "scheduled", "paused", "running"}:
                    result = self._ended_schedule_projection(record, result)
            elif record["settlement"]["state"] not in {"settled", "definition"}:
                result.update(state="interrupted", settlement={"state": "unknown",
                              "resource_release": "unproven"})
            if _ended_unknown(result):
                # Nothing more can be learned about it; the owner may clear the card.
                result["actions"] = ["dismiss"]
        if result != record:
            with self.store.transaction() as connection:
                if (record["kind"] == "agent" and self._same(record, item)
                        and result["settlement"]["state"] == "settled"
                        and "_thread" not in result):
                    # Capture once, after the last callback, not every time
                    # some other work item changes. Never block settlement on UI.
                    try:
                        result["_thread"] = _retained_thread(agent_thread(connection, result, item))
                    except Exception:
                        result["_thread"] = {"partial": True, "goal": "", "rows": []}
                connection.execute("UPDATE desktop_work SET record=? WHERE kind=? AND id=? "
                                   "AND manager_generation=?",
                                   (canonical_json(result), record["kind"],
                                   record["manager_id"], record["manager_generation"]))
                self.events.append("work.updated",
                                   {"kind": result["kind"], "id": result["id"]}, _card(result))
        return json.loads(canonical_json(_card(result)))

    def _ended_schedule_projection(self, record, result):
        """A schedule its scheduler no longer holds: a one-time schedule after its run, or a
        deleted one. Deleting a definition doesn't end a run already executing; only the
        latest run's own recorded result settles it."""
        in_flight = getattr(self.scheduler, "_in_flight", None)
        if not isinstance(in_flight, (set, frozenset)):
            return result  # Running state can't be known; conclude nothing.
        removed = self._removed_definition(record)
        if removed is not None:
            # The scheduler's record of the definition as it removed it names its latest
            # run, including one whose start never reached Work.
            result = dict(result, detail=dict(result.get("detail") or {},
                          run_binding=removed["run_binding"],
                          last_run_binding=removed["last_run_binding"]))
        last_run = record["settlement"].get("last_run")
        if record["manager_id"] in in_flight:
            return dict(result, state="running",
                        settlement={"state": "pending", "last_run": last_run})
        ended = self._ended_schedule_state(record["manager_id"], removed)
        return dict(result, state=ended, settlement={
            "state": "unknown" if ended == "unknown" else "settled", "last_run": last_run})

    def _removed_definition(self, record):
        """The scheduler's complete removal record for this generation, or None."""
        lookup = getattr(self.scheduler, "removed_definition", None)
        removed = lookup(record["manager_id"]) if callable(lookup) else None
        if (not isinstance(removed, dict)
                or removed.get("generation") != record["manager_generation"]):
            return None
        return removed

    def _ended_schedule_state(self, schedule_id, removed):
        """The result of the definition's latest run, from that run's own history entry.

        The scheduler's removal record names the latest run the definition had
        (`run_binding`, else `last_run_binding`). Only a history entry with that run ID
        settles it: completed, failed or unknown. A run that left no entry (cancelled,
        history unavailable, the core stopped) is unknown, never settled from an older
        run. Only a record whose two bindings are explicitly null says the definition
        never ran: cancelled. Without a complete removal record (removed by an older
        version, pruned or damaged) the latest run can't be named, so the ending is
        unknown: Work's own binding may predate a run it never heard start. So is a latest
        run that belongs to an earlier generation of the definition.
        """
        if removed is None:
            return "unknown"
        latest = (removed["run_binding"] if removed["run_binding"] is not None
                  else removed["last_run_binding"])
        if latest is None:
            return "cancelled"
        if latest.get("generation") != removed["generation"]:
            return "unknown"
        path = getattr(getattr(self.scheduler, "history", None), "path", None)
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines() if path else []
        except (OSError, UnicodeError, TypeError):
            lines = []
        for line in reversed(lines):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if (type(entry) is dict and entry.get("schedule_id") == schedule_id
                    and type(entry.get("run_binding")) is dict
                    and entry["run_binding"].get("run_id") == latest["run_id"]):
                return {"success": "completed", "failure": "failed"}.get(entry.get("status"),
                                                                         "unknown")
        return "unknown"

    def _dismiss(self, record):
        """The owner clears a card that ended with an outcome nothing can establish any more.

        Presentation only, like a chat's acknowledged unknown effects: the run's history entry,
        the audit log and the conversation keep what happened, so nothing is resolved or
        replayed by removing the card from Work.
        """
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM desktop_work WHERE kind=? AND id=? "
                               "AND manager_generation=?",
                               (record["kind"], record["manager_id"],
                                record["manager_generation"]))
            # The list reloads on this event; the card is gone from it.
            self.events.append("work.updated", {"kind": record["kind"], "id": record["id"]},
                               dict(_card(record), actions=[]))
        return {"disposition": "done", "settlement": record["settlement"],
                "run_id": record["run_id"], "generation": record["generation"],
                "manager_generation": record["manager_generation"]}

    def refresh_all(self):
        with self.store.transaction() as connection:
            # Leave potentially large saved threads in SQLite on the hot path.
            # Settled cards with no live actions are immutable; agents with
            # descendants or incomplete cleanup still require reconciliation.
            records = [json.loads(row[0]) for row in connection.execute(
                "SELECT json_remove(record,'$._thread') FROM desktop_work "
                "ORDER BY kind,id,manager_generation")]
        items = {}  # one read of each kind's manager per pass: the scheduler's is a full copy
        for record in records:
            if record["kind"] not in items:
                items[record["kind"]] = self._items(record["kind"])
        return [record if (record["kind"] == "agent" and record["state"] in TERMINAL
                           and record["settlement"]["state"] == "settled" and not record["actions"])
                else self.refresh(record, items[record["kind"]]) for record in records]

    def list(self, params=None) -> dict:
        params = params or {}
        if not self.permissions.is_owner(self.authority.owner_id):
            return response_error("unauthorized", "Current profile owner authority required")
        if params.get("kind") is not None and params["kind"] not in KINDS:
            return response_error("bad_request", "Unknown work kind")
        if "agent_id" in params:
            return self._agent_read(params)
        self.prune()
        items = self.refresh_all()
        cards = [r for r in items if r["owner_id"] == self.authority.owner_id
                 and (not params.get("kind") or r["kind"] == params["kind"])
                 and (not params.get("conversation_id") or
                      r["conversation_id"] == params["conversation_id"])]
        if params.get("previews") is True:
            saved = dict(self.store.connection.execute(
                "SELECT json_extract(record,'$.id'),json_extract(record,'$._thread.preview') "
                "FROM desktop_work WHERE kind='agent' AND json_extract(record,'$.owner_id')=?",
                (self.authority.owner_id,)))
            for record in cards:
                if record["kind"] != "agent":
                    continue
                item = self._items("agent").get(record["manager_id"])
                if saved.get(record["id"]):
                    record["preview"] = saved[record["id"]]
                elif self._same(record, item):
                    record["preview"] = agent_preview(item)
        return {"items": cards}

    def _agent_read(self, params):
        # Both the immutable public work id and the chat must match. Never
        # look up an arbitrary manager id, file or provider trajectory.
        cid, key = params.get("conversation_id"), params.get("agent_id")
        if params.get("kind") != "agent" or type(cid) is not str or type(key) is not str:
            return response_error("bad_request", "Expected a bound agent")
        db = self.store.connection
        row = db.execute("""SELECT record FROM desktop_work WHERE kind='agent'
            AND json_extract(record,'$.id')=? AND json_extract(record,'$.conversation_id')=?
            AND json_extract(record,'$.owner_id')=? AND EXISTS
                (SELECT 1 FROM desktop_conversations WHERE id=?)""",
                         (key, cid, self.authority.owner_id, cid)).fetchone()
        if not row:
            return {"items": []}
        record = json.loads(row[0])
        card = self.refresh(record)
        item = self._items("agent").get(record["manager_id"])
        thread = record.get("_thread")
        if thread is None and self._same(record, item):
            thread = agent_thread(db, card, item)
        return {"items": [card], "thread": thread}

    def prune(self) -> int:
        """Finished, settled records don't pile up: keep the newest ``KEEP_FINISHED`` per
        kind and drop those whose chat was deleted. Unknown, interrupted and pending
        records stay. Returns how many records went."""
        def started(record):
            value = record.get("started_at")
            if isinstance(value, (int, float)):
                return float(value)
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
            except ValueError:
                return 0.0

        with self.store.transaction() as connection:
            chats = {row[0] for row in connection.execute("SELECT id FROM desktop_conversations")}
            finished = [record for record in (json.loads(row[0]) for row in connection.execute(
                "SELECT json_remove(record,'$._thread') FROM desktop_work"))
                if record["state"] in TERMINAL and record["settlement"].get("state") == "settled"]
            finished.sort(key=lambda record: (started(record), record["id"]), reverse=True)
            kept, dropped = {}, 0
            for record in finished:
                if record["conversation_id"] in chats:
                    kept[record["kind"]] = kept.get(record["kind"], 0) + 1
                    if kept[record["kind"]] <= KEEP_FINISHED:
                        continue
                connection.execute("DELETE FROM desktop_work WHERE kind=? AND id=? "
                                   "AND manager_generation=?", (record["kind"],
                                   record["manager_id"], record["manager_generation"]))
                dropped += 1
        return dropped

    def resolve(self, kind: str, id: str) -> dict | None:
        """Resolve the protocol's immutable list ID, never a recycled PID/manager ID."""
        if kind not in KINDS or type(id) is not str:
            return None
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT record FROM desktop_work WHERE kind=?",
                                      (kind,)).fetchall()
        record = next((r for row in rows if (r := json.loads(row[0]))["id"] == id), None)
        return self.refresh(record) if record else None

    def binding(self, params):
        """Exact work binding for ControlService reservation and duplicate checks."""
        required = ("kind", "id", "manager_generation", "run_id", "conversation_id")
        if (any(type(params.get(k)) is not str or not params[k] for k in required)
                or type(params.get("generation")) is not int):
            return None
        with self.store.transaction() as connection:
            rows = connection.execute("SELECT record FROM desktop_work WHERE kind=? "
                                      "AND manager_generation=?", (params["kind"],
                                      params["manager_generation"])).fetchall()
        record = next((r for row in rows if (r := json.loads(row[0]))["id"] == params["id"]),
                      None)
        if record and all(record[k] == params[k] for k in required + ("generation",)):
            return record
        return None

    async def control_native(self, message, kind, manager_id, action, *, text=None):
        """Native controls share ControlService command journal, never bypass it."""
        self.requests.assert_bound_request(message)
        # Work belongs to the profile owner, not the conversation issuing this
        # control. Resolve globally, then journal the target's original binding.
        listing = self.list({"kind": kind})
        records = [r for r in listing.get("items", []) if r["manager_id"] == str(manager_id)
                   and r["owner_id"] == message.owner_id and action in r["actions"]]
        if not records and self.controls is not None:
            return await self._ended(message, kind, str(manager_id), action)
        if len(records) != 1 or self.controls is None:
            return UNAVAILABLE
        record = records[0]
        params = {k: record[k] for k in ("kind", "id", "manager_generation", "run_id",
                  "generation", "conversation_id")}
        params.update(control_command_id=str(uuid.uuid4()), action=action)
        if text is not None:
            params["text"] = text
        if kind == "schedule":
            params["revision"] = record["detail"]["revision"]
        return await self.controls.dispatch("work.control", params)

    async def _ended(self, message, kind, manager_id, action):
        """Odin's own answer when Work has no control to offer: the target is unknown or
        has ended. It is read from its manager, never controlled, with the texts and the
        failure Odin's tools give. One answer acts, as Odin's kill does: an ended agent's
        descendants still running are stopped, each through its own journaled control.
        Another owner's work, and a live target with no Work record, keep the refusal."""
        if (message.owner_id != self.authority.owner_id
                or not self.permissions.is_owner(message.owner_id)):
            return UNAVAILABLE
        item = self._items(kind).get(manager_id)
        if item is not None and self._owner_destination(kind, item)[0] != message.owner_id:
            return UNAVAILABLE
        status = _get(item, "status")
        if kind == "agent" and action == "steer":  # send_to_agent
            if item is None or status in TERMINAL:
                # The manager's own words. It queues nothing for an unknown or ended agent.
                return ToolFailure(self.agents.send(manager_id, ""))
        elif kind == "agent" and action == "cancel":  # kill_agent
            return await self._kill_ended_agent(message, manager_id, item)
        elif kind == "task" and action == "cancel":  # cancel_task
            if item is None:
                return ToolFailure(f"No task found with ID `{manager_id}`.")
            if status != "running":
                return ToolFailure(f"Task `{manager_id}` is not running (status: {status}).")
        elif kind == "loop" and action == "stop":  # stop_loop, as LoopManager.stop_loop
            if item is None:
                return ToolFailure(f"No loop found with ID `{manager_id}`.")
            if status != "running":
                return ToolFailure(f"Loop `{manager_id}` is not running (status: {status}).")
        elif kind == "process" and action == "stop":  # manage_process kill, as the registry
            if item is None:
                return ToolFailure(f"No process with PID {manager_id}.")
            if status != "running" and item.session_confirmed_empty:
                return ToolFailure(f"Process {manager_id} already {status}."
                                   + self.processes._remote_cleanup_caveat(item))
            if item.restored:
                if self.authorize_process is None or not self.authorize_process(item):
                    return ToolFailure("Error: process access denied.")
                return ToolFailure("Error: retained process evidence is read-only.")
        return UNAVAILABLE

    async def _kill_ended_agent(self, message, manager_id, item):
        """``kill_agent`` on an agent with no cancel to offer, answered as
        AgentManager.kill_with_receipt answers it: an unknown agent is an error, an ended one
        a success, and the kill goes on to its descendants still running. Odin finds them after
        his cleanup too (the lineage outlives the agent while one runs). The root of each running
        subtree is cancelled through its own Work record, which stops the agents below it and
        their jobs. Only confirmed cancels are counted as sent; a control whose outcome is
        unknown makes the answer a failure that keeps that uncertainty."""
        retired = getattr(self.agents, "_retired_lineage", {}).get(manager_id)
        if item is None and retired is None:
            return ToolFailure(f"Error: Agent '{manager_id}' not found.")
        status = _get(item, "status") if item is not None else retired["status"]
        if status not in TERMINAL:
            return UNAVAILABLE  # live, yet no Work record offers its control
        items = self._items("agent")
        descendants = self.agents.get_descendants(manager_id)
        running = {aid for aid in descendants
                   if aid in items and _get(items[aid], "status") not in TERMINAL}
        # One control per running subtree, its root found through the whole lineage (an ended
        # agent between two running ones too): each running agent is signalled once, as in
        # Odin's cascade, never again while the first cancel's cleanup runs.
        roots = [aid for aid in descendants if aid in running
                 and not running.intersection(self.agents.get_lineage(aid)[:-1])]
        confirmed, unknown, notes, failed = set(), set(), [], False
        for root in roots:
            subtree = {root} | running.intersection(self.agents.get_descendants(root))
            answer = await self.control_native(message, "agent", root, "cancel")
            result = answer.get("result") if isinstance(answer, dict) else None
            if isinstance(result, dict) and result.get("disposition") in {"requested", "done"}:
                confirmed |= subtree
                if result.get("jobs"):
                    notes.append(result["jobs"]["summary"])
                continue
            error = answer.get("error") if isinstance(answer, dict) else None
            if ((isinstance(error, dict) and error.get("disposition") == "outcome_unknown")
                    or getattr(answer, "uncertain_outcome", False)):
                unknown |= subtree  # the cancel may have been applied: never counted as not sent
            failed = failed or isinstance(answer, dict) or is_tool_failure(answer)
            notes.append(f"Agent '{root}': " + (answer if isinstance(answer, str)
                                                  else json.dumps(answer, sort_keys=True)))
        if confirmed == running:
            count = f"Kill signal sent to {len(running)} descendant(s)."
        else:
            count = (f"Kill signal confirmed for {len(confirmed)} of {len(running)} running "
                     "descendant(s)" + (f"; outcome unknown for {len(unknown)} "
                                        "(outcome_unknown=true)." if unknown else "."))
        text = " ".join([f"Agent '{manager_id}' already in terminal state: {status}. {count}",
                         *notes])
        if failed or unknown:
            return ToolFailure(text, uncertain_outcome=bool(unknown))
        return text

    async def apply(self, params, *, owner_context) -> dict:
        """ControlService-only backend. Reservation MUST commit before calling.

        A thrown exception may follow a dispatched signal; ControlService leaves
        that reservation unknown and never retries it. This backend does not
        mint cached receipts or authorize a renderer's claimed owner.
        """
        if (not self.authority.accepts(owner_context) or
                not self.permissions.is_owner(owner_context.owner_id)):
            return response_error("unauthorized", "Authenticated profile owner required")
        record = self.binding(params)
        if record is None or record["owner_id"] != owner_context.owner_id:
            return {"disposition": "not_available", "reason": "stale_target"}
        key = (record["kind"], record["manager_id"])
        async with self._locks.setdefault(key, asyncio.Lock()):
            if (not self.authority.accepts(owner_context) or
                    not self.permissions.is_owner(owner_context.owner_id)):
                return response_error("unauthorized", "Authenticated profile owner required")
            current = self.refresh(record)
            action = params.get("action")
            if action not in current["actions"]:
                return {"disposition": "not_available", "reason": "action_unavailable"}
            if action == "dismiss":
                return self._dismiss(current)
            item = self._items(record["kind"]).get(record["manager_id"])
            if not self._same(record, item):
                return {"disposition": "not_available", "reason": "stale_target"}
            kind, manager_id = record["kind"], record["manager_id"]
            if kind == "agent":
                if action == "steer":
                    text = params.get("text")
                    if type(text) is not str or not text:
                        return response_error("bad_request", "Expected a parent correction")
                    result = self.agents.send(manager_id, text)
                    receipt = {"disposition": "queued", "consumed": False,
                               "sequence": item.inbox_sequence, "detail": result}
                else:
                    # Preserves cascade/lineage ownership, and stops the agents' jobs.
                    _message, cleanup = self.agents.kill_with_receipt(manager_id)
                    receipt = {"disposition": "requested"}
                    jobs = await job_cleanup_evidence(cleanup)
                    if jobs is not None:
                        receipt["jobs"] = jobs
            elif kind in {"task", "workflow"}:
                await item.request_cancel()
                receipt = {"disposition": "requested"}
            elif kind == "loop":
                await self.loops.stop_loop(manager_id)
                receipt = {"disposition": "requested"}
            elif kind == "process":
                if self.authorize_process is None or not self.authorize_process(item):
                    return response_error("unauthorized", "Current process scope is not authorized")
                await self.processes.kill(int(manager_id), authorized=lambda info:
                    self._same(record, info) and self.authority.accepts(owner_context) and
                    self.permissions.is_owner(record["owner_id"]) and
                    self.authorize_process(info))
                receipt = {"disposition": "requested"}
            else:
                if params.get("revision") != current["detail"]["revision"]:
                    return {"disposition": "not_available", "reason": "stale_revision"}
                receipt = await self.scheduler.desktop_control(manager_id, action,
                    expected_binding={"generation": record["manager_generation"],
                                      "revision": params["revision"],
                                      "owner_id": record["owner_id"],
                                      "conversation_id": record["conversation_id"]})
                # The retained scheduler returns its own domain response, not
                # a control receipt. Completion of run_now includes its actual
                # history status; a skipped run was never dispatched.
                if type(receipt) is bool:
                    receipt = {"disposition": "done" if receipt else "not_available"}
                elif "disposition" not in receipt:
                    receipt = {"disposition": "not_available" if
                        receipt.get("status") == "skipped" else "done", "schedule": receipt}
            updated = self.refresh(current)
            # The settlement describes the manager task only: a kill whose jobs are
            # still being stopped stays requested, never done.
            if (receipt["disposition"] == "requested" and
                    updated["settlement"]["state"] == "settled" and
                    receipt.get("jobs", {}).get("state") != "pending"):
                receipt["disposition"] = "done"
            return dict(receipt, settlement=updated["settlement"], run_id=record["run_id"],
                        generation=record["generation"],
                        manager_generation=record["manager_generation"])
