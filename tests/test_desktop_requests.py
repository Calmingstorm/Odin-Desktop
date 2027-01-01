"""Durable request identity and task-owned execution admission."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from src.desktop.authority import OwnerAuthority
from src.desktop.commands import JournalStore
from src.desktop.conversations import ConversationStore
from src.desktop.events import EventJournal
from src.desktop.paths import ProfilePaths
from src.desktop.requests import RequestService
from src.desktop.transcript import TranscriptStore
from src.discord.channel_state import ChannelStateRegistry
from src.permissions.manager import PermissionManager
from src.turn_state import TurnStateStore


class Engine:
    def __init__(self, ledger):
        self.deps = SimpleNamespace(turn_store=ledger, channel_state=ChannelStateRegistry())
        self.calls = []

    async def run(self, message, **_kwargs):
        self.requests.assert_request(message)
        self.calls.append(message.request_id)
        return ("committed answer", False, False, [], False)

    async def record_result(self, _message, _result):
        pass


class Delivery:
    def __init__(self):
        self.replies = []

    def guarded_reply(self, context, text):
        return (context, text)

    async def send_reply(self, context, text, *, guarded):
        assert guarded == (context, text)
        self.replies.append((context, text))


@pytest.fixture
def service(tmp_path):
    paths = ProfilePaths.from_xdg("test", home=tmp_path, environ={})
    authority = OwnerAuthority(paths)
    owner = authority.authenticate_local(peer_uid=authority.owner_uid)
    permissions = PermissionManager(authority)
    token = permissions.set_request_owner(owner)
    store = JournalStore(paths.data_dir / "transport.sqlite3", "test")
    events = EventJournal(store)
    conversations = ConversationStore(store, events)
    transcript = TranscriptStore(store, events, conversations)
    ledger = TurnStateStore(paths.data_dir / "turn-state" / "turns.sqlite3")
    engine, delivery = Engine(ledger), Delivery()
    requests = RequestService(store, conversations, transcript, engine=engine,
                              permissions=permissions, authority=authority, delivery=delivery)
    engine.requests = requests
    cid = conversations.create()["conversation"]["id"]
    yield requests, cid, engine, delivery, store
    ledger.close()
    store.close()
    permissions.reset_request_owner(token)
    authority.release_runtime()


def params(cid, **changes):
    return {"client_submission_id": "submission", "conversation_id": cid,
            "text": "Show a harmless result", **changes}


def test_submission_deduplicates_before_any_execution(service):
    requests, cid, engine, _delivery, _store = service
    first = requests.handle("submission.send", params(cid))
    assert first["ok"] and first["result"]["disposition"] == "accepted"
    assert requests.handle("submission.send", params(cid)) == first
    assert len(requests.snapshot(cid)["queued"]) == 1
    assert engine.calls == []
    conflict = requests.handle("submission.send", params(cid, text="Different"))
    assert conflict["error"]["code"] == "id_conflict"


def test_rollback_admits_no_work_or_transcript(service):
    requests, cid, engine, _delivery, store = service
    with pytest.raises(RuntimeError), store.transaction():
        requests.submit(params(cid))
        raise RuntimeError("rollback")
    assert requests.snapshot(cid)["queued"] == []
    assert requests.transcript.list(cid)["items"] == []
    assert engine.calls == []


def test_validation_and_attachment_only_admission(service):
    requests, cid, _engine, _delivery, _store = service
    empty = requests.handle("submission.send", params(cid, text=""))
    assert empty["error"]["code"] == "bad_request"
    assert requests.handle("submission.send", params("absent"))["error"]["code"] == "not_found"
    result = requests.handle("submission.send", params(
        cid, text="", attachments=[{"ref": "opaque"}]))
    assert result["error"]["code"] == "capability_unavailable"


@pytest.mark.asyncio
async def test_followups_execute_once_in_admission_order(service):
    requests, cid, engine, delivery, _store = service
    first = requests.submit(params(cid))
    second = requests.submit(params(cid, client_submission_id="second", text="Second result"))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert engine.calls == [first["request_id"], second["request_id"]]
    assert [item[0].request_id for item in delivery.replies] == engine.calls
    state = requests.snapshot(cid)
    assert state["running"] is None and state["queued"] == []
    assert [item["outcome"] for item in state["recent"]] == ["completed", "completed"]


@pytest.mark.asyncio
async def test_cancelled_queued_work_never_starts(service):
    requests, cid, engine, _delivery, store = service
    admitted = requests.submit(params(cid))
    with store.transaction() as db:
        db.execute("UPDATE desktop_requests SET state='cancelled' WHERE request_id=?",
                   (admitted["request_id"],))
    await requests.after_commit()
    assert engine.calls == [] and not requests._tasks


@pytest.mark.asyncio
async def test_neutral_envelope_is_not_an_execution_grant(service):
    requests, cid, engine, _delivery, store = service
    admitted = requests.submit(params(cid))
    with store.transaction() as db:
        db.execute("UPDATE desktop_requests SET state='running' WHERE request_id=?",
                   (admitted["request_id"],))
    message = requests.fetch_request(cid, admitted["request_id"])
    assert message.id == admitted["request_id"] and message.channel.id == cid
    assert message.author.id == requests.authority.owner_id
    with pytest.raises(PermissionError):
        await engine.run(message)
    assert requests.binding(cid, message.id, 2) is None
    assert requests.binding(cid, message.id, True) is None


def test_admission_has_no_arbitrary_text_cap(service):
    requests, cid, _engine, _delivery, _store = service
    text = "ordinary text " * 6000
    admitted = requests.submit(params(cid, text=text))
    assert requests.get_request(admitted["request_id"])["text"] == text
    assert requests.transcript.list(cid)["items"][0]["text"] == text


@pytest.mark.asyncio
async def test_delivery_failure_never_reopens_execution(service):
    requests, cid, engine, delivery, _store = service
    async def fail(*_args, **_kwargs):
        raise OSError("Temporary publication failure")
    delivery.send_reply = fail
    admitted = requests.submit(params(cid))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert requests.get_request(admitted["request_id"])["state"] == "completed"
    await requests.after_commit()
    assert engine.calls == [admitted["request_id"]]


@pytest.mark.asyncio
async def test_branch_seed_reset_and_compaction_preservation(service, tmp_path):
    from src.sessions.manager import SessionManager

    requests, parent, engine, _delivery, _store = service
    sessions = SessionManager(max_history=160, max_age_hours=24,
                              persist_dir=str(tmp_path / "model-sessions"))
    engine.deps.sessions = sessions
    requests.transcript.commit(parent, "user", "inherited question")
    requests.transcript.commit(parent, "assistant", "inherited answer")
    child = requests.conversations.create(parent_id=parent)["conversation"]["id"]
    requests.transcript.commit(parent, "assistant", "later parent answer")
    observed = []
    async def run(message, **kwargs):
        requests.assert_request(message)
        observed.append(sessions.get_history(message.conversation_id))
        sessions.add_message(message.conversation_id, "user", kwargs["content"])
        return ("answer", False, False, [], False)
    engine.run = run
    requests.submit(params(child))
    requests.submit(params(child, client_submission_id="followup", text="queued later"))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert [item["content"] for item in observed[0]] == ["inherited question", "inherited answer"]
    assert "queued later" not in str(observed[0])
    assert "later parent answer" not in str(observed)
    # Simulate the retained manager's compacted cache. Next admission must not
    # replace it with the visible transcript.
    sessions.reset(child)
    sessions.add_message(child, "assistant", "compacted history")
    requests.submit(params(child, client_submission_id="third"))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert observed[-1] == [{"role": "assistant", "content": "compacted history"}]
    requests.conversations.reset_context(child, requests.conversations.get(child)["rev"])
    requests.submit(params(child, client_submission_id="after-reset"))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert observed[-1] == []


@pytest.mark.asyncio
async def test_queued_before_reset_without_running_turn_uses_new_lineage(service, tmp_path):
    from src.sessions.manager import SessionManager

    requests, cid, engine, _delivery, _store = service
    engine.deps.sessions = sessions = SessionManager(160, 24, str(tmp_path / "sessions"))
    requests.transcript.commit(cid, "assistant", "OLD HISTORY")
    first = requests.submit(params(cid, text="QUEUED FIRST"))
    second = requests.submit(params(cid, client_submission_id="second", text="QUEUED SECOND"))
    requests.conversations.reset_context(cid, requests.conversations.get(cid)["rev"])
    requests.transcript.commit(cid, "assistant", "NEW HISTORY")
    seen = []

    async def run(message, **kwargs):
        seen.append(sessions.get_history(cid))
        sessions.add_message(cid, "user", kwargs["content"])
        return ("answer", False, False, [], False)

    engine.run = run
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert seen[0] == [{"role": "assistant", "content": "NEW HISTORY"}]
    assert seen[1] == seen[0] + [{"role": "user", "content": "QUEUED FIRST"}]
    epoch = requests.conversations._row(cid)["context_position"]
    assert [row[0] for row in requests.store.connection.execute(
        "SELECT context_position FROM desktop_request_context WHERE request_id IN (?,?)",
        (first["request_id"], second["request_id"]))] == [epoch, epoch]


def test_old_profile_upgrade_pins_started_work_but_not_queued_work(service):
    requests, cid, engine, delivery, store = service
    requests.transcript.commit(cid, "assistant", "old")
    old = requests.submit(params(cid))
    with store.transaction() as db:
        db.execute("UPDATE desktop_requests SET state='completed',started_at=? WHERE request_id=?",
                   ("2026-10-05T00:00:00Z", old["request_id"]))
    requests.conversations.reset_context(cid, requests.conversations.get(cid)["rev"])
    queued = requests.submit(params(cid, client_submission_id="queued"))
    # This is the exact pre-fix domain schema: no private lineage table.
    with store.transaction() as db:
        db.execute("DROP TABLE desktop_request_context")
    store.close()
    reopened = JournalStore(requests.authority.paths.data_dir / "transport.sqlite3", "test")
    try:
        events = EventJournal(reopened)
        conversations = ConversationStore(reopened, events)
        transcript = TranscriptStore(reopened, events, conversations)
        upgraded = RequestService(reopened, conversations, transcript, engine=engine,
            permissions=requests.permissions, authority=requests.authority, delivery=delivery)
        assert upgraded.get_request(queued["request_id"])["state"] == "queued"
        assert [tuple(row) for row in reopened.connection.execute(
            "SELECT request_id,context_position FROM desktop_request_context")
        ] == [(old["request_id"], 0)]
    finally:
        reopened.close()


def test_all_unknown_effects_preserved_as_wire_count(service):
    requests, cid, engine, _delivery, store = service
    admitted = requests.submit(params(cid))
    rid = admitted["request_id"]
    with store.transaction() as db:
        db.execute("UPDATE desktop_requests SET state='running' WHERE request_id=?", (rid,))
    ledger = engine.deps.turn_store
    with ledger._write_lock:
        db = ledger._require()
        db.executemany("""INSERT INTO operations
            (source,channel_id,message_id,turn_generation,generation_seq,tool_call_id,state,
             tool_name,effect_class,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            [("conversation", cid, rid, "ledger-gen", 1, f"call-{i}", "OUTCOME_UNKNOWN",
              "harmless_fake", "EXTERNAL_EFFECT_CAPABLE", 0, 0) for i in range(1100)])
        db.commit()
    requests._finish(requests.fetch_request(cid, rid), "interrupted")
    state = requests.snapshot(cid)
    assert state["recent"][0]["unknown_effects"] == 1100
    assert state["unresolved"] == state["recent"]
    assert len(json.loads(requests.get_request(rid)["unknown_effects"])) == 1100



@pytest.mark.asyncio
async def test_acknowledged_unknown_effects_leave_unresolved_but_stay_recorded(service):
    from src.desktop.controls import ControlService
    from src.discord.channel_state import ChannelStateRegistry
    requests, cid, engine, _delivery, store = service
    rid = requests.submit(params(cid))["request_id"]
    with store.transaction() as db:
        db.execute("UPDATE desktop_requests SET state='running' WHERE request_id=?", (rid,))
    ledger = engine.deps.turn_store
    with ledger._write_lock:
        db = ledger._require()
        db.execute("""INSERT INTO operations
            (source,channel_id,message_id,turn_generation,generation_seq,tool_call_id,state,
             tool_name,effect_class,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            ("conversation", cid, rid, "ledger-gen", 1, "call-1", "OUTCOME_UNKNOWN",
             "harmless_fake", "EXTERNAL_EFFECT_CAPABLE", 0, 0))
        db.commit()
    requests._finish(requests.fetch_request(cid, rid), "completed")
    assert [row["request_id"] for row in requests.snapshot(cid)["unresolved"]] == [rid]
    controls = ControlService(store, requests.events, requests, ChannelStateRegistry(),
                              authority=requests.authority, permissions=requests.permissions)
    answer = await controls.dispatch("effects.acknowledge", {
        "control_command_id": "ack", "conversation_id": cid, "request_id": rid,
        "generation": 1})
    assert answer["result"]["disposition"] == "acknowledged"
    state = requests.snapshot(cid)
    assert state["unresolved"] == []
    assert state["recent"][0]["unknown_effects"] == 1
    assert state["controls"] == []  # never shown as a Steer/Stop line
    with ledger._write_lock:
        assert ledger._require().execute(
            "SELECT state FROM operations WHERE tool_call_id='call-1'").fetchone()[0] == \
            "OUTCOME_UNKNOWN"


@pytest.mark.asyncio
async def test_tool_outbox_projection_survives_retention_and_pairs_invocations(service):
    from src.desktop.delivery import DurableDelivery

    requests, cid, engine, _delivery, store = service
    delivery = DurableDelivery(store, requests.events, transcript_commit=requests.transcript.commit)
    requests.delivery = delivery
    rid = requests.submit(params(cid))["request_id"]
    with store.transaction() as db:
        db.execute("UPDATE desktop_requests SET state='running' WHERE request_id=?", (rid,))
    requests.events.max_events = 0
    async def event(kind, call, **metadata):
        await requests.observe_tool_event({"type": kind, "action": "harmless_fake",
            "channel_id": cid, "metadata": {"turn_id": rid, "call_id": call, **metadata}})
    await event("tool_start", "first")
    await event("tool_start", "second")
    await event("tool_end", "second", elapsed_ms=8, error="failed")
    await event("tool_end", "first", elapsed_ms=12, uncertain_outcome=True)
    assert not list(store.connection.execute("SELECT * FROM journal_events"))
    tools = requests.snapshot(cid)["tools"][rid]
    assert [item["invocation_id"] for item in tools] == ["first", "second"]
    assert [item["outcome"] for item in tools] == ["unknown", "failure"]
    assert [item["duration_ms"] for item in tools] == [12, 8]
    assert tools[0]["event_seq"] < tools[1]["event_seq"]
    assert requests.transcript.snapshot(cid)["tools"][rid] == tools
    page = requests.transcript.handle("messages.list", {"conversation_id": cid, "limit": 10})
    assert page["tools"][rid] == tools


@pytest.mark.asyncio
async def test_step_target_survives_failure_and_default_change(service, tmp_path):
    from src.config.schema import ToolHost, ToolsConfig
    from src.desktop.artifacts import ArtifactStore
    from src.desktop.delivery import DurableDelivery
    from src.desktop.tool_details import ToolDetailsStore
    from src.llm.types import ToolCall
    from src.permissions.host_access import HostAccessManager
    from src.tools.executor import ToolExecutor
    from src.tools.hosts import HostRegistry
    from src.tools.output_retention import OutputStore

    requests, cid, engine, _, store = service
    owner = requests.authority.owner_id
    registry = HostRegistry({"Desk": ToolHost(address="localhost"),
                             "Build": ToolHost(address="192.0.2.1")},
                            default_host="Desk", trust_dir=tmp_path / "trust")
    access = HostAccessManager(tmp_path / "preferences.json",
                               available_hosts_provider=registry.active_aliases,
                               permission_manager=requests.permissions)
    await access.set_default_host(owner, "Build")
    engine.deps.tool_executor = ToolExecutor(ToolsConfig(), host_registry=registry,
        host_access_manager=access, permission_manager=requests.permissions,
        profile_paths=requests.authority.paths)
    evidence = OutputStore(tmp_path / "evidence.sqlite3")
    details = ToolDetailsStore(store, output_store=evidence,
        artifacts=ArtifactStore(store, output_store=evidence), authorize=lambda *_: True)
    requests.delivery = DurableDelivery(store, requests.events, tool_details=details,
                                        transcript_commit=requests.transcript.commit)
    rid = requests.submit(params(cid))["request_id"]
    with store.transaction() as db:
        db.execute("UPDATE desktop_requests SET state='running' WHERE request_id=?", (rid,))
    context = requests.fetch_request(cid, rid).request_context
    call = ToolCall("first", "run_command", {"command": "git status"})
    event = {"action": call.name, "channel_id": cid, "turn_id": rid, "call_id": call.id}
    with details.track(context, call):
        await requests.observe_tool_event({**event, "type": "tool_start"})
        running = requests.snapshot(cid)["tools"][rid][0]
        assert running["target"] == "Build" and running["summary"] == "Check repository status"
        assert "outcome" not in running
        assert details.detail(rid, call.id, owner=owner)["target"] == "Build"
        await access.set_default_host(owner, "")
        await requests.observe_tool_event({**event, "type": "tool_start"})
        details.record(request_id=rid, invocation_id=call.id, owner=owner, conversation_id=cid,
                       tool=call.name, arguments=call.input, delivered_output="failed")
        await requests.observe_tool_event({**event, "type": "tool_end", "error": "failed"})
    assert details.detail(rid, call.id, owner=owner)["target"] == "Build"
    assert requests.transcript.snapshot(cid)["tools"][rid] == [
        {**running, "outcome": "failure", "duration_ms": 0}]
    missing = ToolCall("second", "read_file", {"path": "/a"})
    with details.track(context, missing):
        second = {**event, "action": missing.name, "call_id": missing.id}
        await requests.observe_tool_event({**second, "type": "tool_start"})
        await requests.observe_tool_event({**second, "type": "tool_end", "error": "missing host"})
    assert "target" not in requests.snapshot(cid)["tools"][rid][1]


@pytest.mark.asyncio
async def test_tool_child_has_bound_read_not_execution_authority(service):
    requests, cid, engine, _delivery, _store = service
    async def run(message, **_kwargs):
        async def child():
            requests.assert_bound_request(message)
            with pytest.raises(PermissionError):
                requests.assert_request(message)
        await asyncio.create_task(child())
        return ("answer", False, False, [], False)
    engine.run = run
    requests.submit(params(cid))
    await requests.after_commit()
    await asyncio.gather(*requests._tasks)
    assert requests.snapshot(cid)["recent"][0]["outcome"] == "completed"


@pytest.mark.asyncio
async def test_close_reports_unsettled_execution_without_unbounded_gather(service, monkeypatch):
    requests, _cid, _engine, _delivery, store = service
    release, started = asyncio.Event(), asyncio.Event()
    async def resistant():
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()
    task = asyncio.create_task(resistant())
    requests._tasks.add(task)
    await started.wait()
    wait = asyncio.wait
    async def bounded(tasks, **kwargs):
        return await wait(tasks, timeout=0.01)
    monkeypatch.setattr(asyncio, "wait", bounded)
    try:
        with pytest.raises(RuntimeError, match="still settling"):
            await requests.close()
        assert not task.done()
        assert store.connection.execute("SELECT 1").fetchone()[0] == 1
    finally:
        release.set()
        await task
        requests._tasks.discard(task)


@pytest.mark.asyncio
async def test_real_runner_tool_detail_preserves_sink_output_and_live_authorization(service):
    from src.config.schema import Config
    from src.desktop.artifacts import ArtifactStore
    from src.desktop.delivery import DurableDelivery, PublicationEventJournal
    from src.desktop.services import build_engine_services
    from src.desktop.tool_details import ToolDetailsStore
    from src.llm.types import LLMResponse, ToolCall

    requests, cid, old_engine, _delivery, store = service
    class Provider:
        model, provider_name = "test", "compat"
        def __init__(self):
            self.responses = [LLMResponse(tool_calls=[ToolCall("time-call", "parse_time",
                {"expression": "in 2 hours"})]), LLMResponse(text="Conversion complete.")]
        async def chat_with_tools(self, **_kwargs):
            return self.responses.pop(0)
        async def chat(self, **_kwargs):
            return "COMPLETE"
        async def drain_and_close(self):
            pass
    cfg = Config()
    cfg.openai_codex.enabled = False
    cfg.llm_provider.model = "compat:test"
    cfg.openai_compatible.enabled = True
    cfg.context.directory = str(requests.authority.paths.data_dir / "context")
    cfg.learning.enabled = False
    cfg.browser.enabled = False
    events = PublicationEventJournal(store)
    requests.events = requests.transcript.events = requests.conversations.events = events
    delivery = DurableDelivery(store, events, transcript_commit=requests.transcript.commit,
                               assert_context=requests.assert_delivery_context)
    engine = build_engine_services(cfg, requests.authority.paths, requests.permissions,
                                   delivery=delivery, compatible_client=Provider())
    requests.engine, requests.delivery = engine, delivery
    engine.bind_requests(requests)
    engine.runner._record_tool_detail = requests.record_tool_detail
    engine.deps.audit.set_event_callback(requests.observe_tool_event)
    executor = engine.deps.tool_executor
    artifacts = ArtifactStore(store, output_store=executor._ensure_output_store(),
                              authorize=executor._authorize_output)
    delivery.tool_details = ToolDetailsStore(
        store, output_store=executor._ensure_output_store(),
        artifacts=artifacts, authorize=executor._authorize_output)
    try:
        admitted = requests.submit(params(cid))
        await requests.after_commit()
        await asyncio.gather(*requests._tasks)
        rid = admitted["request_id"]
        detail = delivery.tool_details.detail(rid, "time-call", owner=requests.authority.owner_id,
                                              conversation_id=cid)
        assert detail["tool"] == "parse_time"
        assert detail["arguments"] == {"expression": "in 2 hours"}
        assert "T" in detail["previews"][0]["text"]
        assert requests.snapshot(cid)["tools"][rid][0]["outcome"] == "success"
        executor._builtin_policy._get_readiness = lambda: {}
        assert delivery.tool_details.detail(
            rid, "time-call", owner=requests.authority.owner_id) == detail
    finally:
        await requests.close()
        await engine.close()
        requests.engine = old_engine
