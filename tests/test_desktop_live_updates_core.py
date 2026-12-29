"""Live updates through the real Desktop core (Odin 4.35.0 carry).

A deterministic provider answers a conversation turn with one harmless tool
call whose text is an ``Update: `` line, then a final answer. With the setting
on, the note is committed as an ``update`` message of the request before the
final reply: no notification, not unread, found by search. With it off, the
provider never sees the section and the transcript has no note.
"""
from __future__ import annotations

import asyncio
import errno
import os
from contextlib import AsyncExitStack
from types import SimpleNamespace

import pytest

from src.desktop.core import CoreService, profile_config
from src.discord.live_updates import LIVE_UPDATES_SECTION, note_text
from src.llm.types import LLMResponse, ToolCall
from tests import test_desktop_live_updates_off_parity as parity
from tests import test_desktop_live_updates_resume as resume
from tests.test_desktop_core_lifecycle import connect, profile, request

NOTE = "Update: Checking tomorrow's date first."


class Provider:
    model = "test"
    provider_name = "compat"

    def __init__(self, final: str = "Tomorrow at 9am is noted."):
        self.final = final
        self.calls = 0
        self.systems: list[str] = []
        self.core = None

    async def chat_with_tools(self, **kwargs):
        self.calls += 1
        system = kwargs.get("system")
        provider = kwargs.get("system_provider")
        if callable(provider):
            system = provider()
        self.systems.append(system if isinstance(system, str) else str(system))
        if self.calls == 1:
            return LLMResponse(
                text=NOTE,
                tool_calls=[ToolCall("call-1", "parse_time", {"expression": "tomorrow 9am"})],
                stop_reason="tool_use",
            )
        return LLMResponse(text=self.final)

    async def chat(self, **_kwargs):
        return "COMPLETE"

    async def drain_and_close(self):
        pass


def _configured(on: bool):
    def configured(paths):
        cfg = profile_config(paths)
        cfg.openai_codex.enabled = False
        cfg.openai_compatible.enabled = True
        cfg.llm_provider.model = "compat:test"
        cfg.browser.enabled = False
        cfg.learning.enabled = False
        cfg.live_updates = on
        return cfg
    return configured


async def _turn(tmp_path, *, on: bool, final: str = "Tomorrow at 9am is noted."):
    paths, socket_path, token_file = profile(tmp_path)
    provider = Provider(final)
    core = CoreService(paths, socket_path, token_file, config_provider=_configured(on),
                       runtime_provider=lambda *_args: SimpleNamespace(compatible_client=provider))
    provider.core = core
    async with AsyncExitStack() as cleanup:
        read_fd, write_fd = os.pipe()
        cleanup.callback(os.close, write_fd)
        cleanup.callback(os.close, read_fd)
        cleanup.push_async_callback(core.close)
        await core.start(read_fd)
        reader, writer, _welcome = await connect(socket_path)
        cleanup.push_async_callback(writer.wait_closed)
        cleanup.callback(writer.close)
        created = await request(reader, writer, "conversations.create", {})
        cid = created["result"]["conversation"]["id"]
        sent = await request(reader, writer, "submission.send", {
            "client_submission_id": "live", "conversation_id": cid,
            "text": "When is tomorrow 9am?"})
        assert sent["result"]["request_id"]

        async def settled():
            while core.requests._tasks:
                await asyncio.sleep(0.01)
        await asyncio.wait_for(settled(), 10)
        snapshot = await request(reader, writer, "conversation.snapshot", {"conversation_id": cid})
        messages = snapshot["result"]["messages"]["items"]
        listed = await request(reader, writer, "conversations.list", {})
        search = await request(reader, writer, "search.query",
                               {"query": "tomorrow's date", "role": "update"})
        notifications = core.delivery.notifications.pending()
        return provider, messages, listed, search, notifications, sent["result"]["request_id"], cid


@pytest.mark.asyncio
@pytest.mark.parametrize("helper", [_turn, resume._resumed_turn, parity.capture])
async def test_failed_start_closes_core_and_parent_pipe(tmp_path, monkeypatch, helper):
    real_pipe = os.pipe
    descriptors = []
    started = []

    def parent_pipe():
        descriptors.extend(real_pipe())
        return descriptors

    async def fail_start(core, fd):
        assert fd == descriptors[0]
        started.append(core)
        raise RuntimeError("interrupted startup")

    monkeypatch.setattr(CoreService, "start", fail_start)
    # Replace only the selected helper's os binding, not asyncio's own pipes.
    pipe_os = SimpleNamespace(pipe=parent_pipe, close=os.close)
    with monkeypatch.context() as patch, pytest.raises(RuntimeError, match="interrupted startup"):
        patch.setattr(f"{helper.__module__}.os", pipe_os)
        if helper is _turn:
            await helper(tmp_path, on=True)
        elif helper is resume._resumed_turn:
            await helper(tmp_path, monkeypatch, on=True)
        else:
            await helper(tmp_path)
    assert started[0]._close_complete
    for fd in descriptors:
        with pytest.raises(OSError) as error:
            os.fstat(fd)
        assert error.value.errno == errno.EBADF


@pytest.mark.asyncio
async def test_on_commits_the_note_before_the_final_reply(tmp_path):
    provider, messages, listed, search, notifications, request_id, cid = await _turn(
        tmp_path, on=True)
    roles = [(m["role"], m["text"]) for m in messages]
    assert roles == [
        ("user", "When is tomorrow 9am?"),
        ("update", note_text(NOTE)),
        ("assistant", "Tomorrow at 9am is noted."),
    ]
    note = messages[1]
    assert note["request_id"] == request_id
    # The section rode the request that could carry a note; the stored prompt never has it.
    assert LIVE_UPDATES_SECTION in provider.systems[0]
    # Only the final reply notifies; the note is not unread.
    assert all(n.get("message_id") != note["id"] for n in notifications)
    assert any(n.get("message_id") == messages[2]["id"] for n in notifications)
    # Unread counts only the final reply, never the note.
    conversation = next(c for c in listed["result"]["items"] if c["id"] == cid)
    assert conversation["unread"] in (0, 1)
    # Search finds the note, also with the role filter.
    hits = search["result"]["hits"]
    assert [(h["message_id"], h["role"]) for h in hits] == [(note["id"], "update")]


@pytest.mark.asyncio
async def test_off_sends_no_section_and_commits_no_note(tmp_path):
    provider, messages, _listed, _search, _notifications, _rid, _cid = await _turn(
        tmp_path, on=False)
    assert [(m["role"], m["text"]) for m in messages] == [
        ("user", "When is tomorrow 9am?"),
        ("assistant", "Tomorrow at 9am is noted."),
    ]
    assert all(LIVE_UPDATES_SECTION not in system for system in provider.systems)


@pytest.mark.asyncio
async def test_a_reply_that_starts_with_update_keeps_its_label(tmp_path):
    """Only a note's posted copy loses the label (Odin 4.35.2); a reply is committed as written."""
    _provider, messages, *_rest = await _turn(
        tmp_path, on=True, final="Update: all three checks passed.")
    assert [(m["role"], m["text"]) for m in messages] == [
        ("user", "When is tomorrow 9am?"),
        ("update", note_text(NOTE)),
        ("assistant", "Update: all three checks passed."),
    ]
