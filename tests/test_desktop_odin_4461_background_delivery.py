"""Owner chat delivery after the originating turn, without WebUI post sidecars."""
import asyncio
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

from src.config.schema import ToolHost
from src.tools import ToolResult
from tests.test_desktop_background_core import ToolProvider, cleanup, notified, session
from tests.test_desktop_core_lifecycle import connect, request
from tests.test_desktop_request_core import Provider, service, settled


async def test_long_task_moves_on_in_work_then_posts_one_summary(tmp_path, monkeypatch):
    steps = [{"tool_name": "memory_manage", "tool_input": {"action": "list"},
              "description": f"Read item {i}"} for i in range(20)]
    provider = ToolProvider("delegate_task", {"description": "Read items", "steps": steps})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider, setup_timeout=30)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def read(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            entered.set()
            await release.wait()
        return ToolResult(f"item {calls}: " + "detail " * 25)

    try:
        monkeypatch.setattr("src.discord.background_task._execute_tool", read)
        admitted = await request(reader, writer, "submission.send", {
            "client_submission_id": "read", "conversation_id": cid, "text": "Read items"})
        assert admitted["ok"], admitted
        await asyncio.wait_for(entered.wait(), 10)
        work = await request(reader, writer, "work.list", {"kind": "task"})
        [task] = work["result"]["items"]
        assert task["state"] == "running" and task["detail"]["results"] == 1
        assert "Step 2/20" in task["detail"]["progress"]
        assert "item 1:" in task["detail"]["progress"]
        release.set()
        await settled(core)
        [summary] = notified(core, "task")
        assert len(summary) > 2000 and "item 20:" in summary and "attached" not in summary
        texts = [m["text"] for m in core.transcript.list(cid)["items"]]
        assert texts.count(summary) == 1
        assert not any(text.startswith("**Background Task:") for text in texts)
    finally:
        release.set()
        await cleanup(core, writer, rfd, wfd)


async def test_chat_created_reminder_survives_restart_in_its_own_conversation(tmp_path):
    provider = ToolProvider("schedule_task", {
        "description": "Standup", "action": "reminder", "message": "Bring notes",
        "run_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider, setup_timeout=30)
    try:
        admitted = await request(reader, writer, "submission.send", {
            "client_submission_id": "remind", "conversation_id": cid, "text": "Remind me"})
        assert admitted["ok"], admitted
        await settled(core)
        [row] = core.engine.deps.scheduler.list_all()
        assert row["channel_id"] == cid and row["requester_id"] == core.authority.owner_id
    finally:
        await cleanup(core, writer, rfd, wfd)

    core = service(core.paths, core.socket_path, core.token_file, Provider())
    rfd, wfd = os.pipe()
    await core.start(rfd)
    reader, writer, _ = await connect(core.socket_path)
    try:
        other = await request(reader, writer, "conversations.create", timeout=30)
        other_cid = other["result"]["conversation"]["id"]
        ran = await request(reader, writer, "schedules.run", {"id": row["id"]}, timeout=30)
        assert ran["ok"] and ran["result"]["status"] == "success", ran
        text = "**Scheduled reminder:** Bring notes"
        assert notified(core, "schedule") == [text]
        assert [m["text"] for m in core.transcript.list(cid)["items"]].count(text) == 1
        assert text not in [m["text"] for m in core.transcript.list(other_cid)["items"]]
    finally:
        await cleanup(core, writer, rfd, wfd)


async def test_digest_probes_dispatch_from_the_admitted_task(tmp_path, monkeypatch):
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, Provider(), setup_timeout=30)
    try:
        core.engine.deps.host_registry.publish({"localhost": ToolHost(address="localhost")})
        dispatch = AsyncMock(side_effect=[ToolResult("disk ok"), ToolResult("memory ok")])
        monkeypatch.setattr(core.engine.runner, "dispatch_loop_tool", dispatch)
        saved = await request(reader, writer, "schedules.save", {
            "description": "Status", "action": "digest", "channel_id": cid,
            "cron": "0 9 * * *", "max_retries": 0})
        assert saved["ok"], saved
        ran = await request(reader, writer, "schedules.run", {"id": saved["result"]["id"]})
        assert ran["ok"] and ran["result"]["status"] == "success", ran
        assert dispatch.await_count == 2
        for call in dispatch.await_args_list:
            name, values, message, owner = call.args
            assert name == "run_command" and values["host"] == "localhost"
            assert message.conversation_id == cid and owner == core.authority.owner_id
        [notice] = notified(core, "schedule")
        assert "Daily Infrastructure Digest" in notice and "Collection failed" not in notice
    finally:
        await cleanup(core, writer, rfd, wfd)
