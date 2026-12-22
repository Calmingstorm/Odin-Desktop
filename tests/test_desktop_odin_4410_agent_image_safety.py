"""Odin 4.41.0's tests/test_agent_image_safety.py:
the cases his 4.37.0 to 4.41.0 changed or added.

Desktop starts an agent only for an admitted request.
"""

import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.agents.manager import AgentInfo, _run_agent
from src.llm.kimi import KimiClient
from src.llm.ollama import OllamaClient
from src.llm.openai_codex import CodexChatClient
from src.llm.openai_compatible import OpenAICompatibleClient
from tests.desktop_adapters.carry_4410 import agent_tools, request

SENTINEL = "BASE64_SENTINEL"


async def callback(result):
    tools = agent_tools()
    tools._agent_manager.spawn.return_value = "agent"
    tools._agent_manager._agents = {"agent": MagicMock()}
    tools._tool_loop.dispatch_loop_tool = AsyncMock(return_value=result)
    await tools._handle_spawn_agent(request(), {"label": "image", "goal": "inspect"})
    return tools._agent_manager.spawn.call_args.kwargs["tool_executor_callback"]


def image(data: str = SENTINEL * 1000, media_type: str = "image/png") -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}


def _wire(provider: str, messages: list[dict]) -> tuple[list[str], list[str]]:
    """(tool result texts, native image payloads) as each provider serializes them."""
    if provider == "codex":
        client = CodexChatClient(auth=object(), model="test")
        wire = client._convert_messages_with_tools(messages)
        outputs = [x["output"] for x in wire if x.get("type") == "function_call_output"]
        images = [part["image_url"].rsplit(",", 1)[1] for x in wire
                  if isinstance(x.get("content"), list) for part in x["content"]
                  if part.get("type") == "input_image"]
        return outputs, images
    if provider == "ollama":
        wire = OllamaClient._convert_messages(None, messages, "")
        outputs = [m["content"] for m in wire if m.get("role") == "tool"]
        return outputs, [data for m in wire for data in m.get("images", [])]
    client = KimiClient if provider == "kimi" else OpenAICompatibleClient
    wire = client._convert_messages(None, messages, "")
    outputs = [m["content"] for m in wire if m.get("role") == "tool"]
    images = [part["image_url"]["url"].rsplit(",", 1)[1] for m in wire
              if isinstance(m.get("content"), list) for part in m["content"]
              if part.get("type") == "image_url"]
    return outputs, images


@pytest.mark.parametrize("provider", ["codex", "compatible", "kimi", "ollama"])
async def test_native_image_reaches_providers_only_as_image_parts(provider):
    payload = SENTINEL * 20_000
    cb = await callback({"__image_block__": image(payload), "__prompt__": "Describe it."})
    agent = AgentInfo(id="a", label="a", goal="look", channel_id="c", requester_id="u",
                      requester_name="u", messages=[{"role": "user", "content": "look"}])
    saver = SimpleNamespace(save=AsyncMock())
    responses = [{"tool_calls": [{"id": "image-call", "name": "analyze_image", "input": {}}]},
                 {"text": "It is a chart"}]
    requests = []

    async def iteration(messages, *args, **kwargs):
        requests.append(copy.deepcopy(messages))
        return responses.pop(0)

    await _run_agent(agent, "", [], iteration, cb, max_iterations=2, trajectory_saver=saver)
    assert agent.result == "It is a chart" and len(requests) == 2
    outputs, images = _wire(provider, requests[1])
    assert outputs == ["[Image loaded. Analyze it with this instruction: Describe it.]"]
    assert images == [payload]
    result = requests[1][2]["content"][0]
    assert not result["is_error"] and result["tool_use_id"] == "image-call"
    assert SENTINEL not in json.dumps(requests[1][2])
    trajectory = json.dumps(saver.save.call_args.args[0].to_dict())
    assert SENTINEL not in trajectory and "Describe it." in trajectory
