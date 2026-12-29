"""Desktop's counterpart of Odin's Sound component handle is a live native owner."""

import base64
from pathlib import Path

import pytest

from src.discord.native_tools.sound import SoundTools
from src.llm.types import ToolCall
from tests.fakes.sound import FakeSound
from tests.test_desktop_d17_parity_visibility import execute, graph  # noqa: F401


async def test_component_handles_exist(graph, monkeypatch):  # noqa: F811
    engine, requests, provider, transcript, artifacts, cid, cfg = graph
    native = engine.deps.native_tools
    owner = native.owners["sound"]
    assert isinstance(owner, SoundTools) and owner.studio.available()
    fake = FakeSound()
    monkeypatch.setattr(owner.studio, "_backend", fake)
    await execute(graph, [ToolCall("sound", "generate_audio", {
        "description": "Rain", "seconds": 1})])
    assert {"generate_audio", "audio_library"} <= {t["name"] for t in provider.calls[0]["tools"]}
    [item] = [a for row in transcript.list(cid)["items"] for a in row.get("artifacts", [])]
    assert item["mime"] == "audio/wav" and item["name"] == "rain.wav"
    [wav] = (Path(cfg.tools.local_working_dir) / "sound").glob("*.wav")
    assert (engine.deps.paths.data_dir / "sound" / "clips.sqlite3").is_file()
    page = artifacts.read(item["ref"], 0, artifacts.chunk_bytes, owner=requests.authority.owner_id)
    assert page["eof"] and base64.b64decode(page["data_b64"]) == wav.read_bytes()
    assert len(fake.orders()) == 1
    await requests.close()
    await engine.close()
    assert fake.closed


@pytest.mark.parametrize("disabled", ["generate_audio", "audio_library"])
async def test_each_tool_can_be_disabled_independently(graph, disabled):  # noqa: F811
    engine, requests, _, _, _, _, config = graph
    names = {"generate_audio", "audio_library"}

    def offered():
        return names & {t["name"] for t in engine.deps.tool_catalog.merged_definitions()}

    assert offered() == names
    config.openai_codex.enabled = False
    assert offered() == set()
    config.openai_codex.enabled = True
    assert offered() == names
    config.tools.disabled_tools = [disabled]
    engine.deps.tool_catalog.invalidate()
    assert offered() == names - {disabled}
    answer, _ = await engine.deps.native_tools.dispatch(
        disabled, {"action": "voices"}, message=object(), user_id=requests.authority.owner_id,
        skill_file_delivery="send")
    assert not answer.ok and "disabled" in answer.output.lower()
