"""Odin 4.29.0 (#768) on Desktop's own reply storage: a tool-using reply is kept whole.

Desktop records a committed reply in EngineServices.record_result, its own copy of
Odin's intake code. Before 4.29.0 a reply from a turn with ten or more tool calls
was cut to its last paragraph, so a follow-up lost what it said ("start with #1
and #2" without #1 and #2). Text-only replies keep their 4,000-character cap.
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.desktop.services import EngineServices
from src.sessions.manager import CHAT_RESPONSE_MAX_CHARS


class Sessions:
    def __init__(self):
        self.added = []
        self.save = Mock()

    def add_message(self, conversation_id, role, content):
        self.added.append((conversation_id, role, content))

    def prune(self):
        pass


class Recorder:
    def __init__(self):
        self.reflections = []

    async def _operational_reflection(self, *args, **kwargs):
        self.reflections.append((args, kwargs))


def engine():
    sessions = Sessions()
    deps = SimpleNamespace(
        sessions=sessions, turn_store=None, housekeeping=SimpleNamespace(maybe_cleanup=Mock()),
        channel_state=SimpleNamespace(last_op_details={}), turn_recorder=Recorder())
    services = EngineServices(deps, None)
    services.requests = SimpleNamespace(assert_request=lambda *_a, **_k: None,
                                        context_is_current=lambda _message: True)
    return services, sessions


def message(request_id="request-1"):
    return SimpleNamespace(request_id=request_id, generation=1, conversation_id="conversation",
                           content="Plan the fixes", owner_id="owner")


LONG_REPLY = "\n\n".join(
    [f"#{n}: fix item {n} in its own paragraph, with the reasoning for it. " * 6
     for n in range(1, 13)] + ["Start with #1 and #2."])


@pytest.mark.asyncio
async def test_a_tool_heavy_reply_is_stored_as_written():
    services, sessions = engine()
    tools = [f"tool_{n}" for n in range(14)]
    assert len(LONG_REPLY) > 4000 and len(tools) >= 10
    await services.record_result(message(), (LONG_REPLY, True, False, tools, False))
    assert sessions.added == [("conversation", "assistant", LONG_REPLY)]
    sessions.save.assert_called_once()


@pytest.mark.asyncio
async def test_a_text_only_reply_keeps_its_cap():
    services, sessions = engine()
    await services.record_result(message(), (LONG_REPLY, True, False, [], False))
    assert sessions.added == [("conversation", "assistant",
                               LONG_REPLY[:CHAT_RESPONSE_MAX_CHARS])]


@pytest.mark.asyncio
async def test_a_failed_tool_turn_keeps_its_retry_note():
    services, sessions = engine()
    await services.record_result(message(), (LONG_REPLY, True, True, ["run_command"], False))
    [(_, _, saved)] = sessions.added
    assert saved.startswith("[Previous request used tools (run_command)")
