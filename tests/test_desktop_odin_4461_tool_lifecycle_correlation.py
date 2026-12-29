"""Odin 4.46.1's validated payloads through Desktop's three native dispatch routes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.agents.manager import AgentInfo
from src.agents.tool_cycle import execute_cycle
from src.audit.tool_context import _pending_observers
from src.llm.strict_tool_adapter import compile_catalog
from src.llm.tool_history import assistant_content, normalize_tool_calls
from src.llm.types import LLMResponse, ToolCall
from src.tools.nested_payload import ValidatedNestedPayload
from tests import test_desktop_engine_services

graph = test_desktop_engine_services.graph


@pytest.mark.parametrize("route", ["foreground", "autonomous", "agent"])
@pytest.mark.parametrize("name", ["schedule_task", "update_schedule", "delegate_task"])
async def test_adapter_marker_reaches_native_dispatch_by_identity(graph, monkeypatch, route, name):
    """Storage/audit snapshots may copy, but the executable argument must not."""
    requests, engine, provider, _, cid = graph
    runner = engine.runner
    owner = engine.deps.native_owners["agents" if name == "delegate_task" else "scheduling"]
    invoked = AsyncMock(return_value="ok")
    monkeypatch.setattr(owner, f"_handle_{name}", invoked)
    engine.deps.background_work_ready = True
    adapter = compile_catalog(engine.deps.tool_catalog.merged_definitions())
    wire = next(t["parameters"]["properties"] for t in adapter.wire_tools if t["name"] == name)
    specified = {
        "schedule_task": {"description": "proof", "action": "reminder", "message": "test"},
        "update_schedule": {"schedule_id": "existing", "description": "proof"},
        "delegate_task": {"description": "proof", "steps": [{
            "tool_name": "run_command", "tool_input": '{"command":"uptime"}',
        }]},
    }[name]
    args = {key: specified.get(key) for key in wire}
    if name == "delegate_task":
        step_schema = wire["steps"]["items"]["properties"]
        args["steps"] = [{key: specified["steps"][0].get(key) for key in step_schema}]
    marked = adapter.accept(name, args)
    assert isinstance(marked, ValidatedNestedPayload)
    call = ToolCall("marker", name, marked)
    uid = requests.authority.owner_id
    if route == "foreground":
        provider.responses = [LLMResponse(tool_calls=[call], stop_reason="tool_use"),
                              LLMResponse(text="Done.")]
        receipt = requests.submit({"client_submission_id": "marker", "conversation_id": cid,
                                   "text": "proof"})
        await requests.after_commit()
        await asyncio.gather(*requests._tasks)
        assert requests.get_request(receipt["request_id"])["state"] == "completed"
    elif route == "autonomous":
        message = requests._register_background("loop", "marker", "proof", cid, uid)
        st = SimpleNamespace(msg_proxy=message, user_id=uid, channel_id_str=cid,
                             _iteration_index=3, requester_name=message.owner_name,
                             pending_image_blocks=[])
        async with requests.background_execution(message):
            await runner._run_one_loop_tool(st, call)
    else:
        message = requests._register_background("agent", "marker", "proof", cid, uid)
        async with requests.background_execution(message):
            agent = AgentInfo(id="marker-agent", label="proof", goal="proof", channel_id=cid,
                              requester_id=uid, requester_name=message.owner_name,
                              turn_id="marker-turn")
            accepted_calls = normalize_tool_calls([call])
            assistant_content("", accepted_calls)  # checkpoint copy is not the executable input
            assert isinstance(accepted_calls[0]["input"], ValidatedNestedPayload)

            async def execute(tool_name, incoming):
                return await runner.dispatch_loop_tool(tool_name, incoming, message, uid)

            await execute_cycle(agent, accepted_calls, execute, [], timeouts={}, default_timeout=1)
            await asyncio.gather(*list(_pending_observers))
    invoked.assert_awaited_once()
    assert isinstance(invoked.await_args.args[-1], ValidatedNestedPayload)
    if route != "agent":
        assert invoked.await_args.args[-1] is marked
