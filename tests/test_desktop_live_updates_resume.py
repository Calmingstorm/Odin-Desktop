"""Live updates on a resumed Desktop turn (Odin 4.35.0 carry).

A real conversation turn is suspended by a capacity outage and resumed
automatically through the core, the resume manager and the runner (the harness
of test_desktop_auto_resume). The resumed segment reads the switch at resume
time: on, its note is committed before the final reply under the resumed
request; off, the resumed turn posts nothing and its requests carry no section.
"""
import os
from contextlib import AsyncExitStack

import pytest

from src.discord import turn_resume
from src.discord.live_updates import LIVE_UPDATES_SECTION, note_text
from src.llm.errors import LLMCapacityError
from src.llm.recovery import RecoveryPolicy
from src.llm.types import LLMResponse, ToolCall
from tests.test_desktop_auto_resume import recover_capacity, wait_until
from tests.test_desktop_core_lifecycle import connect, profile, request
from tests.test_desktop_request_core import Provider, configured, service, settled

NOTE = "Update: Resumed; parsing the date now."


async def _resumed_turn(tmp_path, monkeypatch, *, on: bool):
    monkeypatch.setattr(turn_resume, "_AUTO_POLL_SECONDS", 0.01)
    paths, socket_path, token_file = profile(tmp_path)
    provider = Provider()
    core = service(paths, socket_path, token_file, provider)

    def config(paths):
        cfg = configured(paths)
        cfg.turn_state.auto_resume = True
        cfg.turn_state.resume_ttl_hours = 72.0
        cfg.live_updates = on
        return cfg

    core.config_provider = config
    state = {"available": False, "resumed_calls": 0}
    systems: list[str] = []

    async def respond(**kwargs):
        provider.calls += 1
        if not state["available"]:
            raise LLMCapacityError("Temporary test capacity", provider="compat", model="test")
        system = kwargs.get("system")
        overlay = kwargs.get("system_provider")
        if callable(overlay):
            system = overlay()
        systems.append(str(system))
        state["resumed_calls"] += 1
        if state["resumed_calls"] == 1:
            return LLMResponse(
                text=NOTE,
                tool_calls=[ToolCall("call-1", "parse_time", {"expression": "2027-01-15 09:00"})],
                stop_reason="tool_use",
            )
        return LLMResponse(text="Recovered and answered.")

    provider.chat_with_tools = respond
    async with AsyncExitStack() as cleanup:
        read_fd, write_fd = os.pipe()
        cleanup.callback(os.close, write_fd)
        cleanup.callback(os.close, read_fd)
        cleanup.push_async_callback(core.close)
        await core.start(read_fd)
        core.engine.deps.llm_gateway._recovery_policy_source = lambda: RecoveryPolicy(
            deadline_seconds=0.05, backoff_base=0.001, backoff_cap=0.002,
            retry_after_cap=0.005)
        reader, writer, _ = await connect(socket_path)
        cleanup.push_async_callback(writer.wait_closed)
        cleanup.callback(writer.close)
        cid = (await request(reader, writer, "conversations.create", {}))[
            "result"]["conversation"]["id"]
        sent = await request(reader, writer, "submission.send", {
            "client_submission_id": "resume", "conversation_id": cid,
            "text": "Finish this preserved request"})
        rid = sent["result"]["request_id"]
        await settled(core)
        assert core.requests.get_request(rid)["state"] == "suspended"
        state["available"] = True
        recover_capacity(core)
        await wait_until(lambda: core.requests.get_request(rid)["state"] == "completed")
        await settled(core)
        snapshot = await request(reader, writer, "conversation.snapshot", {"conversation_id": cid})
        return snapshot["result"]["messages"]["items"], systems, rid


@pytest.mark.asyncio
async def test_a_resumed_turn_posts_its_note_when_the_switch_is_on(tmp_path, monkeypatch):
    messages, systems, rid = await _resumed_turn(tmp_path, monkeypatch, on=True)
    roles = [m["role"] for m in messages]
    # The suspension notice comes first; the resumed segment's note precedes the reply.
    assert roles[0] == "user" and roles[1] == "assistant"
    assert "temporarily unavailable" in messages[1]["text"]
    assert [(m["role"], m["text"]) for m in messages[2:]] == [
        ("update", note_text(NOTE)),
        ("assistant", "Recovered and answered."),
    ]
    assert messages[2]["request_id"] == rid
    assert LIVE_UPDATES_SECTION in systems[0]


@pytest.mark.asyncio
async def test_a_resumed_turn_posts_nothing_when_the_switch_is_off(tmp_path, monkeypatch):
    messages, systems, _rid = await _resumed_turn(tmp_path, monkeypatch, on=False)
    assert [m["role"] for m in messages] == ["user", "assistant", "assistant"]
    assert messages[-1]["text"] == "Recovered and answered."
    assert all(LIVE_UPDATES_SECTION not in system for system in systems)
