"""Real provider/gateway settlement and reload regressions for v4.10.0."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.config.schema import Config
from src.discord.llm_gateway import LLMGateway
from src.discord.tool_loop import ToolLoopRunner
from src.error_presentation import INCOMPLETE_RESPONSE_NOTE
from src.llm.ollama import OllamaClient
from src.llm.openai_codex import CodexChatClient


def config(**kwargs):
    return Config(discord={"token": "fixture"}, **kwargs)


def gateway(config, **kwargs):
    defaults = dict(
        codex_client=None,
        ollama_client=None,
        kimi_client=None,
        subsystem_guard=None,
        auxiliary_llm_client=None,
        cost_tracker=None,
    )
    return LLMGateway(
        get_config=lambda: config,
        sessions=MagicMock(),
        reflector=MagicMock(),
        **(defaults | kwargs),
    )


class Response:
    status = 200

    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def json(self):
        return self.payload

    async def text(self):
        return json.dumps(self.payload)


@pytest.mark.parametrize("native", [False, True])
async def test_partial_provider_output_is_failed_verbatim_not_retried(native):
    partial = "uncut output\n" * 20000
    if native:
        response = OllamaClient(model="fixture")._parse_response(
            {
                "message": {"content": partial},
                "done": True,
                "done_reason": "length",
            }
        )
    else:

        async def events():
            for event in [
                {"type": "response.output_text.delta", "delta": partial},
                {"type": "response.incomplete", "response": {}},
            ]:
                yield ("data: " + json.dumps(event) + "\n").encode()

        response = await CodexChatClient(auth=MagicMock(), model="gpt-6.1-sol")._read_tool_stream(
            SimpleNamespace(content=events())
        )
    runner = ToolLoopRunner.__new__(ToolLoopRunner)
    runner._channel_state = MagicMock()
    runner._turn_recorder = SimpleNamespace(_save_turn_trajectory=AsyncMock())
    runner._clear_active = MagicMock()
    st = SimpleNamespace(
        _cancel=asyncio.Event(),
        _ch_id="c",
        _req_id="r",
        _trajectory=object(),
        tools_used_in_loop=[],
        trace=None,
    )
    kind, result = await runner._finalize_or_retry(st, response)
    assert kind == "done" and result[2] is True
    assert result[0] == partial + "\n\n" + INCOMPLETE_RESPONSE_NOTE
    assert runner._turn_recorder._save_turn_trajectory.call_args.kwargs["error"] == result[0]


async def test_incomplete_loop_preserves_full_output_and_failure():
    from src.llm.types import LLMResponse

    runner = ToolLoopRunner.__new__(ToolLoopRunner)
    runner._finish_loop = AsyncMock(side_effect=lambda _, text, **kwargs: text)
    text = "partial loop output\n" * 20000
    st = SimpleNamespace(_trajectory=None, final_text="", completed_naturally=False)
    assert runner._record_loop_iteration(st, LLMResponse(text=text, stop_reason="incomplete"), 1)
    assert not st.completed_naturally
    assert (
        await runner._finalize_loop(st) == text + "\n\n" + INCOMPLETE_RESPONSE_NOTE
    )
    assert runner._finish_loop.call_args.kwargs["is_error"] is True


