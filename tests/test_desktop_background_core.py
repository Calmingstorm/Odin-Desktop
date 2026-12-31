"""IPC composition of actual managers, sealed requests and durable result reads."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from src.llm.types import LLMResponse, ToolCall
from tests.test_desktop_core_lifecycle import connect, profile, request
from tests.test_desktop_request_core import Provider, service, settled


class ToolProvider(Provider):
    def __init__(self, name, values):
        super().__init__()
        self.name, self.values = name, values
        self.offered = set()
        self.history = []

    async def chat_with_tools(self, **kwargs):
        self.calls += 1
        self.history.append(kwargs.get("messages", []))
        self.offered.update(tool["name"] for tool in kwargs.get("tools", []))
        if self.calls == 1:
            return LLMResponse(tool_calls=[ToolCall("call", self.name, self.values)],
                               stop_reason="tool_use")
        return LLMResponse(text="The requested work was admitted.")


@pytest.mark.asyncio
async def test_background_reads_share_live_settings_and_effective_runtime_owners(tmp_path):
    from copy import deepcopy
    from types import SimpleNamespace

    from src.web.api._agent_display import agent_display_policy

    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    try:
        deps = core.engine.deps
        assert core.work.display_config is core.settings
        status = (await request(reader, writer, "status.get"))["result"]
        assert f"Agents active: {deps.agent_manager.active_count}" in status["summary"]
        assert f"Loops active: {deps.loop_manager.active_count}" in status["summary"]
        pending = SimpleNamespace(status="pending", model_override=None,
                                  reasoning_effort_override=None)
        replacement = deepcopy(core.config)
        replacement.agents.model = "compat:changed-agent-model"
        replacement.timezone = "Asia/Tokyo"
        core.settings._publish(replacement, [], False)
        assert deps.agent_manager._completion_classifier is deps.completion_classifier
        assert deps.completion_classifier.get_timezone() == "Asia/Tokyo"
        display = agent_display_policy(pending, core.work.display_config)
        assert display["display_model"] == "changed-agent-model"
        assert display["display_model_source"] == "current_inheritance"
        before = await request(reader, writer, "turn_state.list")
        assert before["result"]["availability"] == "available"
        schema = (await request(reader, writer, "settings.schema"))["result"]
        changed = await request(reader, writer, "settings.set", {
            "expected_revision": schema["revision"],
            "changes": [{"path": "turn_state.enabled", "value": False}],
        })
        assert changed["ok"], changed
        assert core.config.turn_state.enabled is False
        assert core.engine.diagnostics()["turn_durability"]["state"] == "on"
        after = await request(reader, writer, "turn_state.list")
        assert after["result"]["availability"] == "available"
    finally:
        await cleanup(core, writer, rfd, wfd)


async def session(tmp_path, provider, *, setup_timeout=3):
    paths, socket_path, token_file = profile(tmp_path)
    core = service(paths, socket_path, token_file, provider)
    read_fd, write_fd = os.pipe()
    await core.start(read_fd)
    reader, writer, _ = await connect(socket_path)
    cid = (await request(reader, writer, "conversations.create",
                         timeout=setup_timeout))["result"]["conversation"]["id"]
    return core, reader, writer, cid, read_fd, write_fd


def notified(core, category):
    """The texts of committed messages whose notification intent has this category."""
    texts = {m["id"]: m["text"] for c in core.conversations.list()["items"]
             for m in core.transcript.list(c["id"])["items"]}
    return [texts[intent["message_id"]] for intent in core.delivery.notifications.pending()
            if intent["category"] == category]


async def cleanup(core, writer, read_fd, write_fd):
    writer.close()
    await writer.wait_closed()
    await core.close()
    os.close(read_fd)
    os.close(write_fd)


@pytest.mark.asyncio
async def test_composed_computer_uses_management_controller_and_single_private_store(tmp_path):
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    try:
        management = core.management.computer
        foreground = core.computer_foreground
        if management.readiness()["management_available"]:
            assert foreground is management._integration
            assert foreground.controller is management.controller
            assert foreground.requests is core.requests
            assert core.requests.computer_foreground is foreground
            assert core.engine.deps.native_owners["computer"] is foreground
            assert core.engine.deps.native_tools.owners["computer"] is foreground
            assert not foreground.published_available
        else:
            assert foreground is None
            assert core.computer_unavailable_reason == management.readiness()["reason"]
        status = await request(reader, writer, "computer.status")
        assert status["ok"], status
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_real_core_native_task_uses_retained_dispatch_and_stored_destination(tmp_path):
    provider = ToolProvider("delegate_task", {"description": "Read temporary memory", "steps": [
        {"tool_name": "memory_manage", "tool_input": {"action": "list"}}]})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider)
    try:
        admitted = await request(reader, writer, "submission.send", {
            "client_submission_id": "task", "conversation_id": cid,
            "text": "Delegate a temporary memory read"})
        assert admitted["ok"]
        await settled(core)
        async with asyncio.timeout(5):
            while any(t.status in {"pending", "running"} for t in
                      core.engine.deps.channel_state.background_tasks.values()):
                await asyncio.sleep(.01)
        tasks = list(core.engine.deps.channel_state.background_tasks.values())
        assert len(tasks) == 1
        assert tasks[0].status == "completed", tasks[0].results
        assert "delegate_task" in provider.offered
        # A mounted Work view gets progress without a manual list refresh. The
        # same lines must not also appear as frozen chat messages (#921).
        updates = [event["payload"] for event in core.work.events.between(0)
                   if event["type"] == "work.updated" and event["payload"]["kind"] == "task"]
        assert any(row["state"] == "running" and "0/1" in row["detail"]["progress"]
                   for row in updates)
        assert any("1/1" in row["detail"]["progress"] for row in updates)
        work = (await request(reader, writer, "work.list", {"kind": "task"}))["result"]["items"]
        assert len(work) == 1 and work[0]["state"] == "completed"
        assert work[0]["conversation_id"] == cid
        messages = core.transcript.list(cid)["items"]
        assert any(m["request_id"] == work[0]["request_id"] for m in messages)
        # L8 (1.0.5): the chat gets the task's result once, with no frozen "0/1" progress
        # post and no second copy of the step results; Work shows the live progress.
        task_notices = [m["text"] for m in messages if m["request_id"] == work[0]["request_id"]]
        assert task_notices[0] == tasks[0].summary_text, task_notices
        assert not any(text.startswith("**Background Task:") for text in task_notices)
        assert sum(text.startswith("**Task complete:") for text in task_notices) == 1
        # L20 (1.0.5): the finished task notifies once, with its summary.
        assert notified(core, "task") == [tasks[0].summary_text]
        response = await request(reader, writer, "work.control", {
            "control_command_id": "settled-task", "kind": "task", "id": work[0]["id"],
            "action": "cancel"})
        assert response["result"]["disposition"] == "not_available"
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_ipc_schedule_report_read_never_reexecutes_and_control_is_deduplicated(
        tmp_path, monkeypatch):
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    calls = []
    output = json.dumps({"format": "paginated_embed_v1", "pages": [
        {"title": "Stored status", "description": "All quiet"}]})

    async def dispatch(message, tool, values):
        core.requests.assert_request(message)
        calls.append((message.request_id, tool, values))
        return output

    monkeypatch.setattr(core._scheduled_handlers, "_dispatch_tool", dispatch)
    try:
        saved = await request(reader, writer, "schedules.save", {
            "description": "Status report", "action": "check", "channel_id": cid,
            "run_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "tool_name": "run_command", "tool_input": {"command": "true", "host": "localhost"},
            "report_format": "paginated_embed_v1"})
        assert saved["ok"], saved
        sid = saved["result"]["id"]
        listing = await request(reader, writer, "work.list", {"kind": "schedule"})
        items = listing["result"]["items"]
        assert len(items) == 1
        control = {"control_command_id": "run-check", "kind": "schedule", "id": items[0]["id"],
                   "action": "run_now"}
        ran = await request(reader, writer, "work.control", control)
        assert ran["ok"], ran
        assert len(calls) == 1, ran
        assert (await request(reader, writer, "work.control", control))["result"] == ran["result"]
        assert len(calls) == 1
        messages = core.transcript.list(cid)["items"]
        reports = [a for m in messages for a in m.get("artifacts", []) if a["kind"] == "report"]
        assert len(reports) == 1
        for _ in range(2):
            page = await request(reader, writer, "reports.page", {
                "report_id": reports[0]["ref"], "page": 1})
            assert page["ok"], page
            assert "Stored status" in page["result"]["text"]
        assert len(calls) == 1
        history = await request(reader, writer, "schedules.history", {"id": sid})
        assert history["ok"] and history["result"][-1]["status"] == "success", history
        posture = await request(reader, writer, "turn_state.list", {})
        assert posture["ok"] and posture["result"]["availability"] == "available"
        assert core.engine.deps.scheduler.list_all() == []
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_real_native_loop_uses_sealed_iteration_and_actual_settlement(tmp_path):
    provider = ToolProvider("start_loop", {"goal": "Read status", "mode": "silent",
        "max_iterations": 1, "interval_seconds": 10})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider)
    try:
        accepted = await request(reader, writer, "submission.send", {
            "client_submission_id": "loop", "conversation_id": cid,
            "text": "Run one status iteration"})
        assert accepted["ok"]
        await settled(core)
        loops = list(core.engine.deps.loop_manager._loops.values())
        assert len(loops) == 1
        await asyncio.wait_for(loops[0]._task, 5)
        work = (await request(reader, writer, "work.list", {"kind": "loop"}))["result"]["items"]
        assert len(work) == 1
        assert work[0]["state"] == "completed", work
        assert work[0]["settlement"]["state"] == "settled", work
        rows = list(core.store.connection.execute(
            "SELECT r.state FROM desktop_requests r JOIN desktop_background_requests b "
            "ON b.request_id=r.request_id WHERE b.kind='loop_iteration'"))
        assert len(rows) == 1 and rows[0][0] == "completed"
        # L20 (1.0.5): the loop's end notifies; its silent iteration posted nothing.
        assert notified(core, "loop") == [
            f"Loop `{loops[0].id}` completed after 1 iterations."]
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_real_native_agent_keeps_manager_budgets_and_completion(tmp_path):
    from src.config.schema import OpenAICompatibleModelProfile

    provider = ToolProvider("spawn_agent", {"label": "status", "goal": "Read status"})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider)
    core.config.agents.model = "compat:test"
    core.config.openai_compatible.model_profiles["test"] = OpenAICompatibleModelProfile(
        total_window_tokens=200000, max_output_tokens=10000, supports_thinking_mode=True)
    core.config.agents.max_iterations = 4
    try:
        accepted = await request(reader, writer, "submission.send", {
            "client_submission_id": "agent", "conversation_id": cid, "text": "Spawn status work"})
        assert accepted["ok"]
        await settled(core)
        agents = list(core.engine.deps.agent_manager._agents.values())
        assert len(agents) == 1, provider.history
        await asyncio.wait_for(agents[0]._task, 5)
        work = (await request(reader, writer, "work.list", {"kind": "agent"}))["result"]["items"]
        assert len(work) == 1 and work[0]["state"] == "completed", work
        assert work[0]["settlement"]["state"] == "settled"
        assert agents[0].iteration_count <= 4
        assert agents[0].requester_id == core.authority.owner_id
        assert core.requests.get_request(work[0]["request_id"])["state"] == "completed"
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_scheduler_background_task_inherits_owner_without_a_window(tmp_path):
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    try:
        saved = await request(reader, writer, "schedules.save", {
            "description": "Quiet reminder", "action": "reminder", "channel_id": cid,
            "run_at": (datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
            "message": "The reminder ran without a connected window."})
        assert saved["ok"], saved
        writer.close()
        await writer.wait_closed()
        async with asyncio.timeout(5):
            while not any("The reminder ran without a connected window." in m["text"]
                          for m in core.transcript.list(cid)["items"]):
                await asyncio.sleep(.05)
        async with asyncio.timeout(5):
            while not (history := await core.engine.deps.scheduler.history.query(
                    saved["result"]["id"])):
                await asyncio.sleep(.01)
        assert history[-1]["status"] == "success"
        assert history[-1]["run_binding"]["owner_id"] == core.authority.owner_id
        # L20 (1.0.5): the reminder raises a desktop notification, not only an unread mark.
        assert notified(core, "schedule") == [
            "**Scheduled reminder:** The reminder ran without a connected window."]
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_schedule_failure_alert_has_separate_settled_delivery_identity(tmp_path, monkeypatch):
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    effects = []

    async def fail(message, *_args):
        core.requests.assert_request(message)
        effects.append(message.request_id)
        raise RuntimeError("Harmless stub failure")

    monkeypatch.setattr(core._scheduled_handlers, "_dispatch_tool", fail)
    try:
        saved = await request(reader, writer, "schedules.save", {
            "description": "Failure notice", "action": "check", "channel_id": cid,
            "cron": "0 0 * * *", "tool_name": "run_command",
            "tool_input": {"command": "true", "host": "localhost"}, "max_retries": 0})
        assert saved["ok"], saved
        for _index in range(3):
            run = await request(reader, writer, "schedules.run", {"id": saved["result"]["id"]})
            assert run["result"]["status"] == "failure", run
        assert len(effects) == 3
        assert any("Scheduled task failing" in m["text"]
                   for m in core.transcript.list(cid)["items"])
        notices = list(core.store.connection.execute(
            "SELECT r.state FROM desktop_requests r JOIN desktop_background_requests b "
            "ON r.request_id=b.request_id WHERE b.run_id LIKE '%:failure:3'"))
        assert len(notices) == 1 and notices[0][0] == "completed"
        assert core.store.connection.execute(
            "SELECT COUNT(*) FROM desktop_requests WHERE state='admitted'").fetchone()[0] == 0
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_native_process_is_registered_with_immutable_public_work_id(tmp_path):
    from src.config.schema import ToolHost

    provider = ToolProvider("manage_process", {"action": "start", "host": "localhost",
                                             "command": "true"})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider)
    core.config.tools.hosts["localhost"] = ToolHost(address="localhost")
    core.engine.deps.host_registry.publish(core.config.tools.hosts)
    Path(core.config.tools.local_working_dir).mkdir(parents=True, mode=0o700)
    try:
        accepted = await request(reader, writer, "submission.send", {
            "client_submission_id": "process", "conversation_id": cid,
            "text": "Run a harmless disposable process"})
        assert accepted["ok"]
        await settled(core)
        items = (await request(reader, writer, "work.list", {"kind": "process"}))["result"]["items"]
        assert items, json.dumps(provider.history)
        assert len(items) == 1
        assert items[0]["id"] != items[0]["manager_id"]
        assert items[0]["conversation_id"] == cid
        assert items[0]["request_id"] == accepted["result"]["request_id"]
        async with asyncio.timeout(5):
            while (items := (await request(reader, writer, "work.list", {
                    "kind": "process"}))["result"]["items"])[0]["settlement"]["state"] != "settled":
                await asyncio.sleep(.01)
        assert items[0]["settlement"]["resource_release"] == "confirmed"
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_schedule_destination_edit_retires_old_work_generation(tmp_path):
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    try:
        created = await request(reader, writer, "conversations.create")
        other = created["result"]["conversation"]["id"]
        saved = await request(reader, writer, "schedules.save", {
            "description": "Move reminder", "action": "reminder", "channel_id": cid,
            "cron": "0 0 * * *", "message": "Bound reminder"})
        assert saved["ok"]
        before = (await request(reader, writer, "work.list", {
            "kind": "schedule"}))["result"]["items"][0]
        moved = await request(reader, writer, "schedules.save", {
            "id": saved["result"]["id"], "channel_id": other})
        assert moved["ok"], moved
        after = (await request(reader, writer, "work.list", {
            "kind": "schedule"}))["result"]["items"]
        assert len(after) == 2
        assert next(item for item in after if item["id"] == before["id"])["actions"] == []
        new = next(item for item in after if item["id"] != before["id"])
        assert new["conversation_id"] == other
        assert new["manager_generation"] != before["manager_generation"]
        cancelled = await request(reader, writer, "work.control", {
            "control_command_id": "retire-reminder", "kind": "schedule", "id": new["id"],
            "action": "cancel"})
        assert cancelled["ok"] and cancelled["result"]["disposition"] == "done", cancelled
        assert core.engine.deps.scheduler.list_all() == []
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
@pytest.mark.parametrize("fence", ["host", "tool", "scope", "generation"])
async def test_ipc_process_control_retains_current_host_tool_and_scope_fences(tmp_path, fence):
    from src.config.schema import ToolHost
    from src.tools.output_authorization import (
        host_binding,
        request_host_authorizer,
        request_scope_id,
        request_tool_scope,
    )
    from src.tools.process_manager import ProcessInfo

    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    owner = core.authority.authenticate_local(peer_uid=core.authority.owner_uid)
    token = core.permissions.set_request_owner(owner)
    registry = core.engine.deps.host_registry
    registry.publish({"test": ToolHost(address="localhost")})
    info = ProcessInfo(777, "harmless", "localhost", 1, owner_id=owner.owner_id,
        origin_channel=cid, host_alias="test", generation="stub-generation",
        host_binding=host_binding(registry.get("test")))
    try:
        assert core._authorize_process(info)
        if fence == "host":
            changed = request_host_authorizer.set(lambda _alias: False)
            variable = request_host_authorizer
        elif fence == "tool":
            changed = request_tool_scope.set(set())
            variable = request_tool_scope
        elif fence == "scope":
            changed = request_scope_id.set("different-scope")
            variable = request_scope_id
        else:
            info.host_binding = dict(info.host_binding, generation="different-host-generation")
            changed = variable = None
        try:
            assert not core._authorize_process(info)
        finally:
            if variable is not None:
                variable.reset(changed)
    finally:
        core.permissions.reset_request_owner(token)
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_schedule_refusals_say_what_to_fix(tmp_path):
    """L21 (1.0.5): every refused schedule came back as "Invalid method parameters", so
    Settings → Work could not say what to fix. The scheduler's reason now passes through."""
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    try:
        base = {"description": "Refused", "action": "reminder", "channel_id": cid, "message": "x"}
        for extra, reason in (
            ({"cron": "0 9 * * *", "cron_timezone": "Mars/Olympus"},
             "Invalid timezone 'Mars/Olympus': 'No time zone found with key Mars/Olympus'"),
            ({"cron": "61 25 * * *"}, "Invalid cron expression: 61 25 * * *"),
            ({}, "Either 'cron', 'run_at', or 'trigger' is required"),
            ({"run_at": "2020-01-01T00:00:00Z"}, "run_at must be offset-aware and in the future"),
            ({"cron": "0 9 * * *", "action": "nope"}, "Invalid schedule action"),
        ):
            refused = await request(reader, writer, "schedules.save", {**base, **extra})
            assert refused["ok"] is False
            assert refused["error"]["code"] == "bad_request"
            assert refused["error"]["message"] == reason
        preview = await request(reader, writer, "schedules.validate_cron", {
            "expression": "0 9 * * *", "timezone": "Mars/Olympus"})
        assert preview["error"]["message"] == "Unknown time zone: Mars/Olympus"
        assert (await request(reader, writer, "schedules.list", {}))["result"] == []
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_work_reads_the_webhook_intake_state(tmp_path):
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider())
    try:
        # Incoming webhooks are off by default, so a trigger schedule's card says so.
        assert core.work.trigger_intake() == core.webhooks.intake_state() == "disabled"
        assert core.webhooks.status()["reason"] == "disabled"
    finally:
        await cleanup(core, writer, rfd, wfd)


@pytest.mark.asyncio
async def test_a_cancelled_task_posts_only_its_last_progress_line(tmp_path, monkeypatch):
    """L8 (1.0.5): with progress posts gone, a cancelled task, which posts no summary,
    still tells the conversation where it stopped."""
    provider = ToolProvider("delegate_task", {"description": "Wait for a release", "steps": [
        {"tool_name": "memory_manage", "tool_input": {"action": "list"}}]})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider)
    entered = asyncio.Event()

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(core.engine.deps.tool_executor, "execute", blocked)
    try:
        accepted = await request(reader, writer, "submission.send", {
            "client_submission_id": "task", "conversation_id": cid, "text": "Delegate a wait"})
        assert accepted["ok"]
        await asyncio.wait_for(entered.wait(), 5)  # the step runs; the task never finishes
        [item] = (await request(reader, writer, "work.list", {"kind": "task"}))["result"]["items"]
        response = await request(reader, writer, "work.control", {
            "control_command_id": "cancel-task", "kind": "task", "id": item["id"],
            "action": "cancel"})
        assert response["ok"], response
        [task] = core.engine.deps.channel_state.background_tasks.values()
        async with asyncio.timeout(5):
            while task.status != "cancelled" or not task._asyncio_task.done():
                await asyncio.sleep(.01)
        notices = [m["text"] for m in core.transcript.list(cid)["items"]
                   if m["request_id"] == item["request_id"]]
        assert len(notices) == 1 and "(CANCELLED)" in notices[0], notices
    finally:
        await cleanup(core, writer, rfd, wfd)
