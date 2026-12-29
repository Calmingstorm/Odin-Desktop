"""An accepted Sound order survives a Desktop core restart without another order (#936)."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.desktop.core import CoreService
from src.llm.types import LLMResponse, ToolCall
from src.tools.sound import ClipLibrary, OpenAISoundBackend, SoundError
from tests.fakes.sound import FakeSound
from tests.test_desktop_core_lifecycle import connect, profile, request
from tests.test_desktop_engine_services import Provider
from tests.test_desktop_management_core import TemporaryKeyring
from tests.test_desktop_request_core import configured, settled
from tests.test_desktop_schedule_lanes import START, Clock


@pytest.fixture
def sound(monkeypatch):
    remote = FakeSound()
    monkeypatch.setattr(OpenAISoundBackend, "call", remote.call)
    monkeypatch.setattr(OpenAISoundBackend, "fetch", remote.fetch)
    monkeypatch.setattr("src.tools.sound.service._POLL_SECONDS", 0)
    monkeypatch.setattr("src.scheduler.scheduler.datetime", Clock)
    monkeypatch.setattr(Clock, "instant", START)
    return remote


@asynccontextmanager
async def running(profile_files, sound, provider):
    paths, socket_path, token_file = profile_files
    config = configured(paths)
    config.openai_codex.enabled = True
    Path(config.tools.local_working_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
    codex = Provider([])
    codex.auth = sound
    core = CoreService(
        paths, socket_path, token_file, secret_backend=TemporaryKeyring(),
        config_provider=lambda _: config,
        runtime_provider=lambda *_: SimpleNamespace(compatible_client=provider, codex_client=codex),
    )
    rfd, wfd = os.pipe()
    writer = None
    try:
        await core.start(rfd)
        reader, writer, welcome = await connect(socket_path)
        assert "schedules.save" in welcome["capabilities"]

        async def rpc(method, params=None):
            response = await request(reader, writer, method, params)
            assert response["ok"], response
            return response["result"]

        yield core, rpc
    finally:
        try:
            if writer is not None:
                writer.close()
                await writer.wait_closed()
            await core.close()
        finally:
            os.close(rfd)
            os.close(wfd)


async def scheduled_order(rpc):
    cid = (await rpc("conversations.create"))["conversation"]["id"]
    item = await rpc("schedules.save", {
        "description": "Rain", "channel_id": cid, "cron": "0 8 * * *", "action": "workflow",
        "steps": [{"tool_name": "generate_audio",
                   "tool_input": {"description": "Rain", "seconds": 1}}],
        "max_retries": 2, "retry_backoff_seconds": 60,
    })
    return cid, item


@pytest.mark.asyncio
async def test_stop_during_accepted_retry_then_find_and_fetch_the_same_clip(tmp_path, sound):
    files = profile(tmp_path)
    paths, _, _ = files
    # Only a definite refusal should get a second attempt. Hold that attempt after
    # Sound returned its task ID and the studio committed it, before any download.
    sound.fail["generate_audio"] = [SoundError("Refused")]
    sound.slow = 1
    sound.hold["get_audio_result"] = asyncio.Event()
    polling = asyncio.Event()
    guards = []

    async with running(files, sound, Provider([])) as (core, rpc):
        cid, item = await scheduled_order(rpc)
        run = await rpc("schedules.run", {"id": item["id"]})
        assert run["status"] == "failure" and not sound.audio, run
        [retry] = await rpc("schedules.list")
        assert len(sound.orders()) == 1, [m["text"] for m in core.transcript.list(cid)["items"]]
        assert retry["retry_count"] == 1, retry
        scheduler = core.engine.deps.scheduler

        def before(function):
            if function == "generate_audio":
                [row] = json.loads(scheduler.data_path.read_text())
                guards.append(row.get("_ordering_retry_at"))
            elif function == "get_audio_result":
                polling.set()

        sound.before = before
        Clock.instant = datetime.fromisoformat(retry["retry_at"])
        scheduler._wake.set()  # Let the core's own authenticated scheduler fire the retry.
        await asyncio.wait_for(polling.wait(), 10)
        assert guards == [retry["retry_at"]]
        [task] = sound.audio
        [clip] = ClipLibrary(paths.data_dir / "sound").clips()
        assert clip.tasks == (task,) and not clip.ready
        assert not Path(clip.path).exists()
        # Exit closes the core while the real scheduler dispatch is still blocked.

    assert not sound.fetched
    sound.hold.clear()
    sound.before = lambda _: None
    provider = Provider([
        LLMResponse(tool_calls=[ToolCall("list", "audio_library", {"action": "clips"})],
                    stop_reason="tool_use"),
        LLMResponse(tool_calls=[ToolCall("fetch", "audio_library", {
            "action": "get_clip", "clip": clip.id, "post": True})], stop_reason="tool_use"),
        LLMResponse(text="Here is the recovered clip."),
    ])
    async with running(files, sound, provider) as (restarted, rpc):
        [kept] = await rpc("schedules.list")
        assert kept["id"] == item["id"] and kept["settlement"] == "unknown"
        assert "retry_at" not in kept and kept["next_run"] == item["next_run"]
        receipt = await rpc("submission.send", {
            "client_submission_id": "recover", "conversation_id": cid,
            "text": "Find the unfinished rain clip and post it.",
        })
        await settled(restarted)
        assert restarted.requests.get_request(receipt["request_id"])["state"] == "completed"
        assert any(clip.id in str(m) and "not fetched yet" in str(m)
                   for m in provider.calls[1]["messages"])
        [saved] = ClipLibrary(paths.data_dir / "sound").clips()
        assert saved.id == clip.id and saved.tasks == (task,) and saved.ready
        messages = restarted.transcript.list(cid)["items"]
        [artifact] = [a for m in messages for a in m.get("artifacts", [])]
        page = await rpc("artifacts.read", {"ref": artifact["ref"], "offset": 0, "length": 8192})
        wav = base64.b64decode(page["data_b64"])
        assert wav.startswith(b"RIFF") and wav == Path(clip.path).read_bytes()
        assert Path(clip.path).parent == Path(restarted.config.tools.local_working_dir) / "sound"

    assert len(sound.audio) == 1 and len(sound.fetched) == 1
    assert [name for name, _, _ in sound.asked] == [
        "generate_audio", "generate_audio", "get_audio_result", "get_audio_result"]
    assert sound.asked[-1][1:] == ({"task_id": task}, sound.audio[task][0])


@pytest.mark.asyncio
async def test_accepted_order_with_failed_download_does_not_queue_another_order(tmp_path, sound):
    # A failed download can renew the file link, not repeat the paid operation.
    sound.fail["fetch"] = [SoundError("Offline"), SoundError("Still offline")]
    async with running(profile(tmp_path), sound, Provider([])) as (_, rpc):
        _, item = await scheduled_order(rpc)
        result = await rpc("schedules.run", {"id": item["id"]})
        assert result["status"] == "failure", result
        [kept] = await rpc("schedules.list")
        assert "retry_at" not in kept and kept["next_run"] == item["next_run"]
        assert len(sound.orders()) == 1 and len(sound.fetched) == 2
