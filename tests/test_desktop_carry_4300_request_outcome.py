"""Odin 4.27.0's turn-end pause against the admitted request's FINAL outcome (PR #164 review).

The runner reports a clean end and pauses an X11 task before Desktop's handoff
finishes. A handoff that then fails (even with Stop pending) makes the request fail, so its
backstop must stop the task: nothing may resume it on the next visual request.
Failing to publish an already committed reply is not an execution failure and
keeps the pause; a request that fails before any reply is published stops it, and so
does one whose terminal "completed" write fails.
Real request admission, runner, opt-in handoff skill, controller and store; an
offline provider and Odin's fake X11 adapter (no display, no network).
Built from Odin's review probe (`tests/test_review_pr164_paths.py`, PR #164).
"""
import asyncio
from types import SimpleNamespace

import pytest

from src.computer.controller import ComputerController
from src.computer.store import ComputerStore
from src.desktop.computer_binding import ComputerForegroundBinding
from src.desktop.controls import ControlService
from src.llm.codex_throttle import current_route
from src.llm.errors import LLMIncompleteResponseError
from src.llm.types import LLMResponse, ToolCall
from src.turn_state import TurnKey, TurnStatus
from tests.test_computer_native_vision_r5 import client
from tests.test_computer_x11_turn_continuity import TurnBackend
from tests.test_desktop_engine_services import graph as engine_graph

graph = engine_graph  # the real Desktop engine services graph

HANDOFF_SKILL = (
    'SKILL_DEFINITION = {"name": "carry_handoff_probe", "description": "Harmless offline'
    ' handoff", "input_schema": {"type": "object", "properties": {}},'
    ' "handoff_to_codex": True}\n'
    "async def execute(inp, context):\n"
    '    return "Offline handoff result"\n'
)
STOPS = {"stop", "stop_during_pause", "stop_at_final_save", "task_cancel",
         "cancel_during_publish", "handoff_stop"}
# case -> (request state, task state after the request, turn-end pauses)
EXPECTED = {
    "clean": ("completed", "paused", 1),
    "stop_during_pause": ("completed", "paused", 1),
    # The committed reply's publication was cancelled, or raised: the execution had
    # completed, so the task keeps its pause.
    "cancel_during_publish": ("completed", "paused", 1),
    "publish_error": ("completed", "paused", 1),
    # The engine's final status update raised before any reply was published: the
    # request failed with a notice, so its backstop stops the task.
    "failure_during_status": ("failed", "cancelled", 1),
    "stop": ("cancelled", "cancelled", 0),
    "stop_at_final_save": ("completed", "cancelled", 0),
    "error": ("failed", "cancelled", 0),
    "task_cancel": ("interrupted", "cancelled", 0),
    # The runner paused, then the handoff failed: the backstop stops the task.
    "handoff_error": ("failed", "cancelled", 1),
    "handoff_stop": ("failed", "cancelled", 1),
    # The terminal "completed" write itself failed: the request is recorded failed with
    # no reply, so its task stops (Odin's round-2 probe).
    "failed_terminal_commit": ("failed", "cancelled", 1),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(EXPECTED))
async def test_the_request_outcome_decides_the_turn_end_pause(graph, tmp_path, monkeypatch, case):
    requests, engine, _, transcript, cid = graph
    deps = engine.deps
    config = deps.get_config()
    config.openai_codex.enabled = True
    config.llm_provider.model = "gpt-5.6-sol"
    config.computer.enabled = True
    codex = client()
    deps.llm_gateway.codex_client = codex
    entered, observer_cleaned, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    backend = TurnBackend()
    original_detach = backend.detach

    async def detach():
        result = await original_detach()
        observer_cleaned.set()
        return result

    backend.detach = detach
    if case == "stop_during_pause":
        original_pause = backend.pause

        async def pause():
            entered.set()
            await release.wait()
            return await original_pause()

        backend.pause = pause
    if case == "stop_at_final_save":
        original_save = deps.turn_recorder._save_turn_trajectory

        async def save(*args, **kwargs):
            if kwargs.get("final_response") == "Inspection complete.":
                entered.set()
                await release.wait()
            return await original_save(*args, **kwargs)

        monkeypatch.setattr(deps.turn_recorder, "_save_turn_trajectory", save)
    calls = []

    async def chat_with_tools(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            return LLMResponse(tool_calls=[ToolCall("start", "computer_session",
                                                    {"operation": "start"})],
                               stop_reason="tool_use")
        if len(calls) == 2:
            if case in {"stop", "task_cancel"}:
                entered.set()
                await release.wait()
            if case == "error":
                raise RuntimeError("carry-test provider failure")
            if case.startswith("handoff_"):
                return LLMResponse(tool_calls=[ToolCall("handoff", "carry_handoff_probe", {})],
                                   stop_reason="tool_use")
            return LLMResponse(text="Inspection complete.")
        if len(calls) == 3:
            return LLMResponse(tool_calls=[ToolCall("observe", "computer_observe", {})],
                               stop_reason="tool_use")
        return LLMResponse(text="Fresh view inspected.")

    monkeypatch.setattr(codex, "chat_with_tools", chat_with_tools)

    handoff_cancel = None

    async def chat(messages, system, max_tokens=None, *, model=None):
        nonlocal handoff_cancel
        handoff = any("Respond to the user based on the tool result" in str(m.get("content"))
                      for m in messages)
        if case.startswith("handoff_") and handoff:
            if case == "handoff_stop":
                handoff_cancel = current_route.get().cancel_event
                entered.set()
                await release.wait()
            raise LLMIncompleteResponseError("carry partial", partial_text="Partial handoff")
        return "COMPLETE"

    monkeypatch.setattr(codex, "chat", chat)
    if case.startswith("handoff_"):
        created = deps.skill_manager.create_skill("carry_handoff_probe", HANDOFF_SKILL)
        assert "created" in created.lower()
        assert deps.skill_manager.should_handoff_to_codex("carry_handoff_probe")

    async def no_http(*args, **kwargs):
        raise AssertionError("unexpected aiohttp request in an offline replay")

    monkeypatch.setattr("aiohttp.ClientSession._request", no_http)
    codex.auth.is_configured = lambda: True
    store = ComputerStore(tmp_path / "carry.sqlite3", tmp_path / "evidence")
    controller = ComputerController(store, lambda _: backend, lambda _: False, enabled=True)
    facade = ComputerForegroundBinding(requests, config=config, controller=controller)
    facade._readiness = lambda: {"foreground_available": True}
    requests.computer_foreground = deps.native_owners["computer"] = facade
    deps.tool_catalog.invalidate()
    assert deps.readiness().get("computer_session")
    controls = ControlService(requests.store, requests.events, requests, deps.channel_state,
                              authority=requests.authority, permissions=requests.permissions)
    if case == "cancel_during_publish":
        original_drain = requests.delivery.drain

        async def drain(*a, **kw):
            if any(m["text"] == "Inspection complete." for m in transcript.read_conversation(cid)):
                entered.set()
                await release.wait()
            return await original_drain(*a, **kw)

        monkeypatch.setattr(requests.delivery, "drain", drain)
    if case == "publish_error":
        original_send = requests.delivery.send_reply

        async def send_reply(*a, **kw):
            await original_send(*a, **kw)
            raise OSError("carry-test publication failure after the commit")

        monkeypatch.setattr(requests.delivery, "send_reply", send_reply)
    if case == "failure_during_status":
        original_status = requests.delivery.set_status

        async def set_status(*a, **kw):
            if kw.get("task_end"):
                raise OSError("carry-test final presence failure")
            return await original_status(*a, **kw)

        monkeypatch.setattr(requests.delivery, "set_status", set_status)

    if case == "failed_terminal_commit":
        requests.store.connection.execute("""CREATE TEMP TRIGGER fail_completion
            BEFORE UPDATE OF state ON desktop_requests WHEN NEW.state = 'completed'
            BEGIN SELECT RAISE(ABORT, 'synthetic terminal write failure'); END""")

    async def submit(label):
        result = requests.submit({"client_submission_id": label, "conversation_id": cid,
                                  "text": label})
        await requests.after_commit()
        return result["request_id"], requests._workers[cid]

    try:
        rid, worker = await submit("Inspect the synthetic receiver")
        stop_result = None
        if case in STOPS:
            await asyncio.wait_for(entered.wait(), 5)
            assert backend.captures == 1
            if case in {"task_cancel", "cancel_during_publish"}:
                worker.cancel()
            else:
                stop_result = (await controls.dispatch("control.stop", {
                    "control_command_id": "carry-stop", "conversation_id": cid,
                    "request_id": rid, "generation": 1}))["result"]["disposition"]
                if case in {"stop", "stop_at_final_save"}:
                    assert stop_result == "requested"
                    await asyncio.wait_for(observer_cleaned.wait(), 5)
                elif case == "handoff_stop":
                    # Only the separate reply is still live. Stop can interrupt its
                    # throttle wait, not roll back the already completed skill.
                    assert stop_result == "requested"
                    assert handoff_cancel.is_set()
                    assert requests.get_request(rid)["state"] == "stop_requested"
                else:
                    # The runner had already ended: the stop finds no running turn.
                    assert stop_result == "not_running"
            release.set()
        await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), 5)
        grant = store.find_session(SimpleNamespace(owner_id=requests.authority.owner_id,
                                                   channel_id=cid, host_id="localhost"))
        state = requests.get_request(rid)["state"]
        assert (state, grant.state, backend.pauses) == EXPECTED[case]
        assert backend.captures == 1 and not backend.actions
        if case == "failure_during_status":
            # The turn ledger completed, yet the request failed before its reply was
            # published: the conversation ends with the failure notice, not a reply.
            durable = deps.turn_store.turn_status_sync(TurnKey("conversation", cid, rid))
            assert durable == TurnStatus.TERMINAL_COMPLETED
            assert transcript.read_conversation(cid)[-1]["text"].startswith(
                "Tool execution failed: OSError")
        if case in {"cancel_during_publish", "publish_error"}:
            assert any(m["text"] == "Inspection complete."
                       for m in transcript.read_conversation(cid))
        if case.startswith("handoff_"):
            assert transcript.read_conversation(cid)[-1]["text"] == (
                "Partial handoff\n\n[Provider marked this response incomplete.]")
        if case == "handoff_stop":
            assert deps.turn_store.turn_status_sync(
                TurnKey("conversation", cid, rid)) == TurnStatus.TERMINAL_COMPLETED
            assert [e["payload"]["disposition"] for e in requests.events.between(0)
                    if e["type"] == "control.receipt"
                    and e["payload"]["control_command_id"] == "carry-stop"] == ["requested"]
        if case == "failed_terminal_commit":
            assert not any(m["role"] == "assistant"
                           for m in transcript.read_conversation(cid))
            requests.store.connection.execute("DROP TRIGGER fail_completion")
        if case in {"clean", "stop_during_pause", "handoff_error", "handoff_stop",
                    "failed_terminal_commit"}:
            rid2, worker2 = await submit("Inspect the same synthetic receiver again")
            await asyncio.wait_for(worker2, 5)
            assert requests.get_request(rid2)["state"] == "completed"
            if grant.state == "paused":
                # A completed request's task resumes with fresh pixels, no old action.
                assert backend.resumes == 1 and backend.captures == 2 and not backend.actions
                assert '"turn_resumed":true' in str(calls[-1]["messages"])
            else:
                # A failed request's task stays stopped: nothing resumes or captures.
                assert backend.resumes == 0 and backend.captures == 1 and not backend.actions
                assert store.get_session(grant.session_id).state == "cancelled"
                assert '"turn_resumed":true' not in str(calls[-1]["messages"])
    finally:
        release.set()
        await asyncio.gather(*requests._tasks, return_exceptions=True)
        await controller.close()
        store.close()
