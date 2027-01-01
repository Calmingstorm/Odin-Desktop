"""Agent views use the same admitted owner/manager and control journal as Work."""
import json

import pytest

from src.agents.manager import AgentState
from src.desktop.protocol import encode_frame
from src.desktop.work import KEEP_FINISHED, _retained_thread
from src.discord.background_task import BackgroundTask
from src.llm.tool_history import assistant_content
from tests.test_desktop_work import _controls, agent, bound
from tests.test_desktop_work import work as work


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


def test_retained_agents_fit_the_previous_versions_unfiltered_work_list(work):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register('agent', 'a', parent)
    item.messages = [{'role': 'assistant', 'content': str(i) + 'x' * 7700} for i in range(15)]
    item.result = 'Final result ' + '界' * 12000
    item.transition(AgentState.COMPLETED)
    service.list()
    service.agents._agents.clear()
    # 1.14.1 returns every field of each retained work record in one IPC frame.
    record = json.loads(service.store.connection.execute(
        'SELECT record FROM desktop_work').fetchone()[0])
    encode_frame({'t': 'res', 'result': {'items': [record] * KEEP_FINISHED}})
    saved = read(service, card)['thread']
    assert saved['partial'] and saved['rows'][-1]['text'] == item.result
    assert saved['rows'][-2]['text'].startswith('14x')


def test_a_long_finished_thread_keeps_its_end_within_the_limit():
    mark = "… [shortened]"
    saved = _retained_thread({"goal": "g" * 60_000, "partial": False, "rows": [
        {"kind": "error", "text": "界" * 30_000}, {"kind": "update", "text": "u" * 56_000}]})
    assert saved["goal"] == "g" * 2000 + mark and saved["partial"]
    assert [row["kind"] for row in saved["rows"]] == ["update"]
    saved = _retained_thread({"goal": "Check", "partial": False, "rows": [
        {"kind": "update", "text": "Started"}, {"kind": "result", "text": "r" * 90_000}]})
    assert saved["rows"] == [{"kind": "update", "text": "Started"},
                             {"kind": "result", "text": "r" * 4000 + mark}]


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
            {"type": "tool_result", "tool_use_id": "two", "content": "held",
             "status": "not_executed"}]},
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
    count = service.store.connection.execute("SELECT COUNT(*) FROM desktop_conversations")
    assert count.fetchone()[0] == 1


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
    correction = bound(card, "steer", control_command_id="two", text="From parent")
    await controls.dispatch("work.control", correction)
    assert item.drain_inbox()
    rows = read(service, card)["thread"]["rows"]
    assert [(r["kind"], r["text"]) for r in rows] == [
        ("steer", "From user"), ("parent", "From parent")]
    assert not any(r.get("queued") for r in rows)


def test_fail_closed_foreign_chat_wrong_public_id_and_successor(work):
    service, parent, _ = work
    first = agent(service, parent)
    card = service.register("agent", "a", parent)
    assert service.list({"agent_id": card["id"]})["error"]["code"] == "bad_request"
    assert read(service, dict(card, conversation_id="another")) == {"items": []}
    assert read(service, dict(card, id="a")) == {"items": []}
    agent(service, parent, created_at=first.created_at + 10).goal = "other generation"
    result = read(service, card)
    assert result["thread"] is None and "other generation" not in json.dumps(result)


def test_running_preview_report_and_error_are_distinct(work):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register("agent", "a", parent)
    assert service.register("agent", "a", parent) == card
    item.phase = "executing_tool"
    item.messages = [{"role": "assistant", "content": assistant_content("", [
        {"id": "one", "name": "run_script", "input": {"interpreter": "python3"}}])}]
    assert service.list({"previews": True})["items"][0]["preview"] == "Run a Python script"
    item.messages.extend([
        {"role": "assistant", "content": assistant_content("", [
            {"id": "two", "name": "report_to_parent", "input": {"message": "Build passed"}}])},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "two", "content": "accepted"}]},
    ])
    thread = read(service, card)["thread"]
    assert thread["preview"] == "Build passed"
    assert thread["rows"][-1] == {"kind": "report", "text": "Build passed"}
    item.error = "Disconnected"
    assert read(service, card)["thread"]["rows"][-1] == {"kind": "error", "text": item.error}


def test_unavailable_tool_blocks_do_not_expose_private_data(work):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register("agent", "a", parent)
    item.messages = [
        {"role": "assistant", "content": "x" * 256_001},
        {"role": "assistant", "content": [None] * 120 + [
            {"type": "tool_use", "id": "bad", "name": None},
            {"type": "tool_use", "id": "raw", "name": "custom", "input": {"data": b"private"}},
        ]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "raw",
                                      "content": [b"private"]}]},
    ]
    thread = read(service, card)["thread"]
    assert thread["partial"] and thread["preview"] == item.goal
    update, call = thread["rows"]
    assert update["text"] == "[Large block omitted]"
    assert call["arguments"] == "[Arguments unavailable]" and call["output"] == ""
    assert "private" not in json.dumps(thread)


def test_mixed_work_list_and_partial_history_still_show_settled_agent(work, monkeypatch):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register("agent", "a", parent)
    service.tasks["t"] = BackgroundTask("t", "noop", [], parent.conversation_id, "Owner",
                                         requester_id=parent.owner_id)
    service.register("task", "t", parent)
    present = {c["kind"]: c for c in service.list({"previews": True})["items"]}
    assert present["agent"]["preview"] == item.goal and "preview" not in present["task"]

    def unavailable(*args):
        raise ValueError("invalid old message")

    with monkeypatch.context() as patch:
        patch.setattr("src.desktop.work.agent_thread", unavailable)
        item.transition(AgentState.COMPLETED)
        service.list()
    assert read(service, card)["thread"] == {"partial": True, "goal": "", "rows": []}


@pytest.mark.asyncio
async def test_consumed_steer_does_not_reappear_as_queued_after_history_rolls_over(work):
    service, parent, _ = work
    item = agent(service, parent)
    card = service.register("agent", "a", parent)
    steer = bound(card, "steer", control_command_id="one", text="Look again", from_panel=True)
    await _controls(service).dispatch("work.control", steer)
    assert item.drain_inbox()
    item.messages.extend([{"role": "assistant", "content": "Working"}] * 161)
    thread = read(service, card)["thread"]
    assert thread["partial"] and all(row["kind"] == "update" for row in thread["rows"])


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
