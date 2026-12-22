"""Odin 4.41.0's tests/test_tool_lifecycle_correlation.py:
the cases his 4.37.0 to 4.41.0 changed or added.

This bare runner has no output store. Desktop refuses to deliver without one, and nothing
here is long enough to need it, so delivery hands the text back.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.audit.logger import AuditLogger
from src.config.schema import ToolsConfig
from src.discord.tool_loop import ToolLoopRunner
from src.observability.correlation import reset_turn, set_turn
from src.tools.result_validator import ToolResult


@pytest.fixture(autouse=True)
def _whole_output(monkeypatch):
    monkeypatch.setattr("src.tools.runtime_delivery.deliver_runtime_output",
                        lambda _, result, **kwargs: result)


def harness(tmp_path, native=False, failure=None):
    runner = object.__new__(ToolLoopRunner)
    events = []
    runner._get_config = lambda: SimpleNamespace(tools=ToolsConfig(tool_timeouts={
        "run_script": 1,
        "read_channel": 1,
    }))

    async def emitted(entry):
        events.append(entry)

    runner._audit = AuditLogger(str(tmp_path / "audit.jsonl"))
    runner._audit.set_event_callback(emitted)
    result = ToolResult(output="ordinary result", ok=True)
    runner._tool_executor = SimpleNamespace(
        config=runner._get_config().tools,
        _recovery_enabled=True,
        check_permission=Mock(return_value=None),
        execute=AsyncMock(return_value=result, side_effect=failure),
    )
    runner._native_tools = SimpleNamespace(
        handles=lambda _: native,
        dispatch=AsyncMock(
            return_value=(result, SimpleNamespace(rebuild_system_prompt=False)),
            side_effect=failure,
        ),
    )
    runner._mcp_manager = None
    runner._record_tool_detail = None
    runner._delivery = SimpleNamespace(set_status=AsyncMock())
    runner._channel_state = SimpleNamespace(track_action=Mock())
    proxy = SimpleNamespace(channel=SimpleNamespace(id="c"), author=SimpleNamespace(id="u"))
    st = SimpleNamespace(
        message=proxy,
        msg_proxy=proxy,
        user_id="u",
        iteration=3,
        _iteration_index=3,
        channel_id_str="c",
        requester_name="User",
        tool_timeout=1,
        durability=SimpleNamespace(before_tool=AsyncMock(), after_tool=AsyncMock()),
        policy=SimpleNamespace(skill_file_delivery="stage"),
        pending_image_blocks=[],
    )
    return runner, st, events


def block(call_id="call-1", tool="run_script"):
    return SimpleNamespace(
        id=call_id,
        name=tool,
        parse_error=None,
        input={
            "host": "localhost",
            "script": "private shell body",
            "nested": {"password": "test-secret-never-store"},
        },
    )


def correlation(record):
    """Same explicit dimensions as the UI; no name/time based guessing."""
    metadata = record.get("metadata", {})
    return (
        record.get("originating_turn_id") or record.get("turn", {}).get("turn_id"),
        record.get("agent_id", ""),
        record.get("iteration", metadata.get("iteration")),
        record.get("call_id", metadata.get("call_id")),
        record["tool_name"],
        record.get("channel_id"),
        record["user_id"],
    )


@pytest.mark.parametrize("available", [False, True])
async def test_rejected_post_action_image_keeps_single_failed_receipt(tmp_path, available):
    runner, st, _ = harness(tmp_path, native=True)
    receipt = {"status": "unknown", "action_id": "stroke-1"}
    image = {
        "__computer_frame__": {},
        "__image_block__": {},
        "__computer_action_receipt__": receipt,
    }
    runner._native_tools.dispatch.return_value = (
        image,
        SimpleNamespace(rebuild_system_prompt=False),
    )
    computer = SimpleNamespace(
        validate_delivery=AsyncMock(side_effect=ValueError("expired")),
        reserves_tool=lambda _: False,
    )
    runner._computer_service = lambda: computer if available else None
    token = set_turn(turn_id="turn-image")
    try:
        result = await runner._run_one_tool(st, block(tool="computer_act"))
    finally:
        reset_turn(token)
    assert result["content"].count("Next step:") == 1
    assert "Stop input; have the operator inspect safety and release state" in result["content"]
    assert "observe" not in result["content"].lower()
    assert '"action_id": "stroke-1"' in result["content"]
    assert st.pending_image_blocks == []
    assert st._computer_frame_error
    records = await runner._audit.search()
    assert len(records) == 2
    assert len({correlation(record) for record in records}) == 1
    assert records[0]["type"] == "tool_end"
    assert records[0]["error"] == "computer_observation_rejected"
    assert await runner._audit.count_by_tool() == {"computer_act": 1}


@pytest.mark.parametrize("delivery_ok", [False, True])
async def test_post_action_image_preserves_private_audit_metadata(tmp_path, delivery_ok):
    runner, st, _ = harness(tmp_path, native=True)
    receipt = {"status": "not_satisfied", "verification": {
        "reason": "target_changed_observe_again"}, "execution": {"released": True}}
    image = {"__computer_frame__": {}, "__image_block__": {"type": "image"},
             "__prompt__": "Inspect the changed target", "__computer_action_receipt__": receipt,
             "__computer_action_receipt_without_view__": {
                 **receipt, "next_action": "observe_fresh"},
             "__computer_audit_metadata__": {"computer_reason_code": "target_changed_observe_again",
                                             "computer_input_outcome": "released_verified"}}
    runner._native_tools.dispatch.return_value = (
        image, SimpleNamespace(rebuild_system_prompt=False))
    runner._computer_service = lambda: SimpleNamespace(
        validate_delivery=AsyncMock(return_value=None if delivery_ok else None,
                                    side_effect=None if delivery_ok else ValueError("expired")),
        reserves_tool=lambda _: False)
    result = await runner._run_one_tool(st, block(tool="computer_act"))
    if not delivery_ok:
        assert '"next_action": "observe_fresh"' in result["content"]
        assert "No current view was delivered" in result["content"]
        assert "do not replay" in result["content"]
        assert "Inspect the changed target" not in result["content"]
    rows = await runner._audit.search()
    terminal = next(row for row in rows if row.get("type") == "tool_end")
    assert terminal["audit_metadata"] == image["__computer_audit_metadata__"]
    assert terminal["error"] == ("computer_not_satisfied" if delivery_ok
                                 else "computer_observation_rejected")
    assert "__computer_audit_metadata__" not in terminal["result_summary"]
