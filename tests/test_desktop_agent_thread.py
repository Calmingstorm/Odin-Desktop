"""Agent views use the same admitted owner/manager and control journal as Work."""
import json

import pytest

from src.agents.manager import AgentState
from src.llm.tool_history import assistant_content
from tests.test_desktop_work import _controls, agent, bound, work as work


def read(service, record):
    return service.list({"kind": "agent", "agent_id": record["id"],
                         "conversation_id": record["conversation_id"]})


def test_completion_feedback_marks_only_its_answer_and_stays_private(work):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register("agent", "a", parent)
    item.messages = [
        {"role": "assistant", "content": "Looking into it"},
        {"role": "assistant", "content": assistant_content("Almost done", [])},
        {"role": "user", "provenance": "agent_completion_classifier", "content": "private check"},
    ]
    thread = read(service, card)["thread"]
    assert thread["rows"] == [
        {"kind": "update", "text": "Looking into it"},
        {"kind": "update", "text": "Almost done", "sent_back": True},
    ]
    assert "private check" not in json.dumps(thread)
    item.messages.append({"role": "assistant", "content": "Now done"})
    item.result = "Now done"
    rows = read(service, card)["thread"]["rows"]
    assert rows[:-1] == thread["rows"]
    assert rows[-1]["kind"] == "result" and "sent_back" not in rows[-1]


def test_selective_projection_and_durable_terminal_thread(work):
    service, parent, _ = work
    child = service.requests.issue(parent.owner_id, parent.conversation_id, "background")
    item = agent(service, child, turn_id=parent.request_id)
    item.goal = "Check a file"
    card = service.register("agent", "a", child, parent_message=parent)
    assert card["request_id"] == "background" and card["detail"]["turn_id"] == parent.request_id
    item.messages = [
        {"role": "user", "content": "do not show this internal reminder"},
        {"role": "assistant", "content": [
            {"type": "reasoning_content", "reasoning_content": "do not show this reasoning"},
            *assistant_content("Inspecting", [
                {"id": "one", "name": "read_file", "input": {"path": "a.py"}},
                {"id": "two", "name": "analyze_audio", "input": {"path": "do not show this path"}},
            ])]},
    ]
    item.tool_execution_count = 1
    thread = read(service, card)["thread"]
    assert thread["rows"][1]["summary"] == "Read a.py"
    assert thread["rows"][1]["status"] == "pending"
    assert "do not show" not in json.dumps(thread)
    item.messages.extend([
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "one", "content": "file output",
             "status": "succeeded", "audio_blocks": [b"private bytes"]},
            {"type": "tool_result", "tool_use_id": "two", "content": "held", "status": "not_executed"}]},
        {"role": "assistant", "content": assistant_content("Report text", [])}])
    item.result = "Report text"
    item.ended_at = item.created_at + 20
    item.transition(AgentState.COMPLETED)
    listed = service.list()["items"]
    assert listed[0]["detail"]["tool_count"] == 1 and not listed[0]["actions"]
    assert "file output" not in json.dumps([listed, service.events.between(0)])
    service.agents._agents.clear()
    saved = read(service, card)["thread"]
    assert saved["goal"] == item.goal
    assert [row["kind"] for row in saved["rows"]] == ["update", "call", "call", "result"]
    assert saved["rows"][1]["output"] == "file output"
    assert saved["rows"][2]["status"] == "not_executed"
    assert service.list({"previews": True})["items"][0]["preview"] == "Report text"
    assert "do not show" not in json.dumps(saved)
    assert service.store.connection.execute("SELECT COUNT(*) FROM desktop_conversations").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_exactly_once_and_speaker_provenance(work):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register("agent", "a", parent)
    controls = _controls(service)
    send = bound(card, "steer", control_command_id="one", text="From user", from_panel=True)
    answer = await controls.dispatch("work.control", send)
    assert answer["result"]["disposition"] == "queued"
    assert await controls.dispatch("work.control", send) == answer
    [line] = read(service, card)["thread"]["rows"]
    assert line["kind"] == "steer" and line["queued"] and line["text"] == "From user"
    assert item.last_consumed_sequence == 0
    await controls.dispatch("work.control", bound(card, "steer", control_command_id="two", text="From parent"))
    assert item.drain_inbox()
    rows = read(service, card)["thread"]["rows"]
    assert [(r["kind"], r["text"]) for r in rows] == [("steer", "From user"), ("parent", "From parent")]
    assert not any(r.get("queued") for r in rows)


def test_fail_closed_foreign_chat_wrong_public_id_and_successor(work):
    service, parent, _ = work
    first = agent(service, parent)
    card = service.register("agent", "a", parent)
    assert read(service, dict(card, conversation_id="another")) == {"items": []}
    assert read(service, dict(card, id="a")) == {"items": []}
    agent(service, parent, created_at=first.created_at + 10).goal = "other generation"
    result = read(service, card)
    assert result["thread"] is None and "other generation" not in json.dumps(result)


def test_long_tool_history_is_bounded_and_newest_result_survives(work):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register("agent", "a", parent)
    item.messages = [{"role": "assistant", "content": "x" * 12000} for _ in range(300)]
    item.result = "last response"
    item.transition(AgentState.COMPLETED)
    thread = read(service, card)["thread"]
    assert thread["partial"] and thread["rows"][-1]["text"] == item.result
    assert len(json.dumps(thread)) < 110000
