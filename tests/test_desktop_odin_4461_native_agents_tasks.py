"""Native task lookups keep the owner and conversation after Sound registration."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.discord.native_tools.registry import NativeToolDispatcher, register_native_handlers
from tests.test_native_agents_tasks import _task, _tools


@pytest.mark.parametrize("uid,cid,visible", [
    ("owner", "here", True), ("other", "here", False), ("owner", "elsewhere", False),
    ("admin", "elsewhere", False), ("", "here", False), ("guest", "here", False),
])
async def test_dispatch_scopes_tasks(uid, cid, visible):
    tools = _tools()
    task = _task(desc="owner-private-output")
    task.requester_id, task.conversation_id = "owner", "here"
    tools._channel_state.background_tasks["T1"] = task
    owners = {key: MagicMock() for key in (
        "channel_ops", "media", "sound", "scheduling", "knowledge", "memory", "skills")}
    dispatcher = NativeToolDispatcher(
        owners={**owners, "agents": tools}, skill_manager=MagicMock(), tool_catalog=MagicMock(),
        prompt_builder=MagicMock(), channel_state=tools._channel_state,
    )
    register_native_handlers(dispatcher)
    assert dispatcher.handles("generate_audio") and dispatcher.handles("audio_library")

    async def dispatch(fields):
        result, _ = await dispatcher.dispatch(
            "list_tasks", fields, message=SimpleNamespace(conversation_id=cid, owner_id=uid),
            user_id=uid, skill_file_delivery="stage",
        )
        return result

    assert ("owner-private-output" in await dispatch({})) is visible
    detail = await dispatch({"task_id": "T1"})
    assert ("owner-private-output" in detail) is visible
    if not visible:
        assert detail.replace("T1", "absent") == await dispatch({"task_id": "absent"})
