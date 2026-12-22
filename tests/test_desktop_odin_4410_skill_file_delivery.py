"""Odin 4.41.0's delivery of what a skill posts (#894), in Desktop's delegated tasks.

Chat, schedules, agents and loops are in test_desktop_skill_delivery.py and
test_desktop_background_skill_delivery.py. A delegated task gave its skills no conversation,
so what they posted was lost.
"""

from __future__ import annotations

import asyncio
import base64

import pytest

from src.discord.response_guards import scrub_response_secrets
from tests.test_desktop_background_core import ToolProvider, cleanup, session
from tests.test_desktop_core_lifecycle import request
from tests.test_desktop_request_core import settled

CHART_SKILL = '''
SKILL_DEFINITION = {"name": "disk_chart", "description": "Post a disk usage chart.",
                    "input_schema": {"type": "object", "properties": {}}}
async def execute(inp, context):
    await context.post_message("disk usage: password=fixture-secret")
    await context.post_file(b"PNG...", "disk.png", "today: password=fixture-secret")
    return "Chart posted."
'''


@pytest.mark.parametrize("step", [
    {"tool_name": "disk_chart", "tool_input": {}},
    {"tool_name": "invoke_skill", "tool_input": {"name": "disk_chart", "input": {}}},
], ids=["by name", "invoke_skill"])
async def test_a_delegated_task_gives_skills_its_conversation(tmp_path, step):
    provider = ToolProvider("delegate_task", {"description": "chart", "steps": [step]})
    core, reader, writer, cid, rfd, wfd = await session(tmp_path, provider, setup_timeout=30)
    try:
        assert "created" in core.engine.deps.skill_manager.create_skill("disk_chart", CHART_SKILL)
        admitted = await request(reader, writer, "submission.send", {
            "client_submission_id": "chart", "conversation_id": cid, "text": "Chart the disk"})
        assert admitted["ok"], admitted
        await settled(core)
        async with asyncio.timeout(10):
            tasks = core.engine.deps.channel_state.background_tasks
            while not tasks or any(task.status in {"pending", "running"}
                                   for task in tasks.values()):
                await asyncio.sleep(0.01)
        [task] = tasks.values()
        assert task.status == "completed", task.results
        rows = core.transcript.list(cid)["items"]
        [said] = [row for row in rows if row["text"].startswith("disk usage:")]
        [posted] = [row for row in rows if row.get("artifacts")]
        assert said["text"] == scrub_response_secrets("disk usage: password=fixture-secret")
        assert posted["text"] == scrub_response_secrets("today: password=fixture-secret")
        assert "fixture-secret" not in said["text"] + posted["text"]
        # Both belong to the task's own work, not to the request that started it.
        assert said["request_id"] == posted["request_id"] != admitted["result"]["request_id"]
        [chart] = posted["artifacts"]
        assert chart["name"] == "disk.png"
        page = await request(reader, writer, "artifacts.read", {
            "ref": chart["ref"], "offset": 0, "length": 100})
        assert base64.b64decode(page["result"]["data_b64"]) == b"PNG..."
    finally:
        await cleanup(core, writer, rfd, wfd)
