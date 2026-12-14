"""Spawned agents see native image results (analyze_image) as real images.

Aaron, 2026-10-15: agents handle images natively, as Odin's main turn does. A
native marker takes the typed path MCP media already uses; nothing becomes tool
text, trajectory or audit content. The guards he approved: a malformed marker
is a bounded, pixel-free error before any text delivery; the repetition
fingerprint includes the pixels; images are dropped, oldest seen first, only
when the next request would otherwise fail.
"""
from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import src.llm.context_compressor as cc
from src.agents import image_retention
from src.agents.manager import (
    AgentInfo,
    AgentManager,
    AgentState,
    _call_llm_with_recovery,
)
from src.audit.tool_context import _pending_observers
from src.llm.context_compressor import estimate_message_images
from src.tools.media_result import (
    append_image_messages,
    tool_image_content,
)
from src.tools.result_validator import ToolResult
from tests.fakes import make_bot
from tests.test_mcp_media_surfaces_checkpoint import image
from tests.test_native_agents_tasks import _cfg, _fake_gateway, _message, _tools

PIXELS = ("NATIVE_PIXELS_A", "NATIVE_PIXELS_B", "NATIVE_PIXELS_C")
PROMPT = "Which shape is inside the other?"
EFFECTS = SimpleNamespace(rebuild_system_prompt=False)
DONE = {"text": "done", "tool_calls": [], "stop_reason": "end_turn"}


@pytest.fixture(autouse=True)
def isolated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def marker(data: str, prompt: str = PROMPT) -> dict:
    return {"__image_block__": image(data), "__prompt__": prompt}


def _capturing(fake) -> list:
    requests = []
    original = fake.chat_with_tools

    async def chat_with_tools(**kwargs):
        requests.append(copy.deepcopy(kwargs["messages"]))
        return await original(**kwargs)

    fake.chat_with_tools = chat_with_tools
    return requests


def _native_bot(fake, *results):
    bot = make_bot(fake_llm=fake)
    bot.native_tools.handles = lambda name: name == "analyze_image"
    bot.native_tools.dispatch = AsyncMock(side_effect=[(result, EFFECTS) for result in results])
    return bot


async def _spawned(bot, fake):
    agents = AgentManager()
    saver = SimpleNamespace(save=AsyncMock())
    cfg = _cfg()
    cfg.agents.max_iterations = 2
    tools = _tools(get_config=lambda: cfg, llm_gateway=_fake_gateway(fake),
                   agent_manager=agents, agent_trajectory_saver=saver, tool_loop=bot.tool_loop)
    spawned = await tools._handle_spawn_agent(_message(), {"label": "vision", "goal": "inspect"})
    assert "spawned" in spawned
    agent_id = next(iter(agents._agents))
    return agents, agent_id, agents._agents[agent_id], saver


async def _finish(agents, agent_id, agent):
    try:
        await asyncio.wait_for(agent._task, timeout=5)
    finally:
        if not agent._task.done():
            agent._task.cancel()
            await asyncio.gather(agent._task, return_exceptions=True)


async def _settled_audit(bot) -> str:
    if _pending_observers:
        await asyncio.gather(*list(_pending_observers), return_exceptions=True)
    return json.dumps(await bot.audit.search(), default=str)


def _records(messages: list[dict]) -> list[dict]:
    return [b for m in messages if isinstance(m.get("content"), list)
            for b in m["content"] if b.get("type") == "tool_result"]


def _sent(messages: list[dict]) -> dict:
    """{call id: (pixels, notes)} for each labelled tool-image group."""
    groups = {}
    for message in messages:
        content = message.get("content")
        if message.get("role") != "user" or not isinstance(content, list) or not content:
            continue
        label = content[0]
        if label.get("type") != "text" or "image(s) from tool" not in label.get("text", ""):
            continue
        call = label["text"].split(", call ", 1)[1].split(",", 1)[0]
        groups[call] = (
            [b["source"]["data"] for b in content[1:] if b.get("type") == "image"],
            [b["text"] for b in content[1:] if b.get("type") == "text"],
        )
    return groups


def _looks(pixels):
    return ToolResult(f"[Image loaded. Analyze it with this instruction: {PROMPT}]",
                      image_blocks=(image(pixels),))


def _cycle(index: int, *pixels: str, result_size: int = 0) -> list[dict]:
    call = f"c{index}"
    group: list[dict] = []
    append_image_messages(group, tool_image_content(
        [image(p) for p in pixels], "analyze_image", call))
    return [
        {"role": "assistant", "content": [{"type": "tool_use", "id": call,
                                           "name": "analyze_image",
                                           "input": {"path": f"/tmp/{index}.png"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call,
                                      "content": "[Image loaded. Analyze it with this "
                                                 "instruction: compare]" + "r" * result_size}]},
        *group,
    ]


def _text_cycle(index: int, size: int) -> list[dict]:
    call = f"t{index}"
    return [
        {"role": "assistant", "content": [{"type": "tool_use", "id": call, "name": "read_file",
                                           "input": {"path": f"/tmp/{index}.txt"}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": call,
                                      "content": "log:" + "x" * size}]},
    ]


def _history(*cycles: tuple[str, ...]) -> list[dict]:
    messages: list[dict] = [{"role": "user", "content": "TASK: compare the renders"}]
    for index, pixels in enumerate(cycles):
        messages.extend(_cycle(index, *pixels))
    return messages


def _agent(messages: list[dict]) -> AgentInfo:
    agent = AgentInfo(id="vision", label="vision", goal="compare", channel_id="room",
                      requester_id="owner", requester_name="Owner")
    agent.messages = messages
    agent.iteration_timeout = 50.0
    return agent


def _scripted(*outcomes):
    calls: list[list[dict]] = []
    queue = list(outcomes)

    async def cb(messages, system_prompt, tools, generation_state=None):
        calls.append(copy.deepcopy(messages))
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return cb, calls


def _recording_compressor(monkeypatch) -> list[int]:
    targets: list[int] = []
    real = cc.emergency_compress_for_window

    def recording(messages, *, target_chars, stats=None):
        targets.append(target_chars)
        return real(messages, target_chars=target_chars)

    monkeypatch.setattr("src.llm.context_compressor.emergency_compress_for_window", recording)
    return targets


CODEX = {"plan": {"is_codex": True}}


def _size_limit(monkeypatch, limit: int) -> None:
    monkeypatch.setattr(image_retention, "REQUEST_PAYLOAD_LIMIT", limit)


def _bound(messages: list[dict]) -> int:
    return image_retention.request_bytes_bound(
        messages, image_retention.fixed_request_bytes("sys", []))


def _measuring(*outcomes):
    """A Codex-shaped callback: it measures as the agent's request assembly does.

    A request over the limit raises before anything is "sent"; ``sent`` records
    only the requests that passed the measurement.
    """
    sent: list[list[dict]] = []
    queue = list(outcomes)

    async def cb(messages, system_prompt, tools, generation_state=None):
        image_retention.check_request_size(messages, system_prompt, tools,
                                           provider="codex", model="gpt-6.1-sol")
        sent.append(copy.deepcopy(messages))
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    return cb, sent


class TestRequestSizeLimit:


    async def test_a_request_that_cannot_fit_is_never_sent(self, monkeypatch):
        agent = _agent(_history(("SEEN",), ("FRESH",)))
        _size_limit(monkeypatch, 1_000)
        cb, sent = _measuring(DONE)
        assert await _call_llm_with_recovery(
            agent, cb, "sys", [], rescue_ladder=(), generation_state={}) is None
        assert sent == []
        assert agent.state == AgentState.FAILED
        assert agent.error == "request too large for the model"  # provider-free label
        assert estimate_message_images(agent.messages) == 0


class TestInconsistentMeasurement:
    async def test_a_refusal_the_manager_cannot_act_on_fails_instead_of_resending(self):
        agent = _agent(_history(("P0",)))
        before = copy.deepcopy(agent.messages)
        cb, calls = _scripted(image_retention.RequestTooLargeError(0, provider="codex"), DONE)
        assert await _call_llm_with_recovery(
            agent, cb, "sys", [], rescue_ladder=(), generation_state={}) is None
        assert len(calls) == 1 and agent.messages == before
        assert agent.state == AgentState.FAILED
        assert agent.error == "request too large for the model"  # provider-free label


