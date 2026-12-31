"""Off-path parity for Desktop live updates (Odin 4.35.0 carry).

With ``live_updates`` off (the default), a conversation turn must behave exactly
as it did before the feature existed. A deterministic provider answers with a
tool call whose text is an ``Update: `` line (which must be ignored while off),
then a final answer. Every provider request, the transcript and the published
event kinds are captured through the real core.

The golden was captured by running this module's ``capture()`` on Desktop
master ``35c34695`` (1.11.0) with ``src`` resolved to that tree; it is static.
Only run-specific values are normalized: the temporary profile path, the source
tree's own path (the prompt names the install root), generated identifiers and
the prompt clock (frozen). The golden records tool requests only. Check the
plain completion request separately, including its date prefix since #959.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import re
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.desktop.core import CoreService, profile_config
from src.discord.completion import CLASSIFIER_SYSTEM_PROMPT
from src.llm.types import LLMResponse, ToolCall
from tests.test_desktop_core_lifecycle import connect, profile, request

_GOLDEN = Path(__file__).parent / "fixtures" / "desktop_live_updates_off_parity.json"
_FROZEN_CLOCK = "Thursday, January 01, 2026 at 12:00 AM UTC (UTC: 2026-01-01 00:00)"
_IDS = re.compile(
    r"\b(?:[a-z]{1,3}_)?[0-9a-f]{32}\b"
    r"|\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
)


class _Provider:
    model = "test"
    provider_name = "compat"

    def __init__(self):
        self.calls: list[dict] = []
        self.judgments: list[dict] = []

    async def chat_with_tools(self, **kwargs):
        system = kwargs.get("system")
        provider = kwargs.get("system_provider")
        if callable(provider):
            system = provider()
        self.calls.append({
            "system": system,
            "messages": copy.deepcopy(kwargs.get("messages")),
            "tools": sorted(t.get("name", "") for t in kwargs.get("tools") or []),
            "keys": sorted(k for k in kwargs if k != "system_provider"),
        })
        if len(self.calls) == 1:
            return LLMResponse(
                text="Update: Parsing the date first.",
                tool_calls=[ToolCall("call-1", "parse_time", {"expression": "2027-01-15 09:00"})],
                stop_reason="tool_use",
            )
        return LLMResponse(text="It is Friday, January 15, 2027 at 9:00 AM.")

    async def chat(self, **kwargs):
        if kwargs.get("system") == CLASSIFIER_SYSTEM_PROMPT:
            self.judgments.append(copy.deepcopy(kwargs["messages"]))
        return "COMPLETE"

    async def drain_and_close(self):
        pass


def _configured(paths):
    cfg = profile_config(paths)
    cfg.openai_codex.enabled = False
    cfg.openai_compatible.enabled = True
    cfg.llm_provider.model = "compat:test"
    cfg.browser.enabled = False
    cfg.learning.enabled = False
    return cfg


_SOURCE_ROOT = str(Path(__file__).resolve().parent.parent)


def _normalize(value, root: str, ids: dict[str, str]):
    if isinstance(value, dict):
        return {k: _normalize(v, root, ids) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize(v, root, ids) for v in value]
    if isinstance(value, str):
        text = value.replace(root, "<tmp>").replace(_SOURCE_ROOT, "<source>")

        def stable(match: re.Match) -> str:
            return ids.setdefault(match.group(0), f"<id{len(ids) + 1}>")

        return _IDS.sub(stable, text)
    return value


def _digest(text: str) -> dict:
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "chars": len(text)}


async def capture(tmp_path: Path) -> dict:
    """The off-path record of one scripted conversation turn (master-compatible)."""
    paths, socket_path, token_file = profile(tmp_path)
    provider = _Provider()
    core = CoreService(paths, socket_path, token_file, config_provider=_configured,
                       runtime_provider=lambda *_args: SimpleNamespace(compatible_client=provider))
    kinds: list[str] = []
    with patch("src.llm.system_prompt._format_datetime", lambda *_a, **_k: _FROZEN_CLOCK):
        async with AsyncExitStack() as cleanup:
            cleanup.enter_context(patch("src.discord.completion.datetime", SimpleNamespace(
                now=lambda tz: datetime(2026, 1, 1, tzinfo=tz))))
            read_fd, write_fd = os.pipe()
            cleanup.callback(os.close, write_fd)
            cleanup.callback(os.close, read_fd)
            cleanup.push_async_callback(core.close)
            await core.start(read_fd)
            original = core.events.append

            def recording(kind, *args, **kwargs):
                kinds.append(kind)
                return original(kind, *args, **kwargs)

            # Record the turn, not the core's shutdown status event.
            cleanup.enter_context(patch.object(core.events, "append", recording))
            reader, writer, _welcome = await connect(socket_path)
            cleanup.push_async_callback(writer.wait_closed)
            cleanup.callback(writer.close)
            created = await request(reader, writer, "conversations.create", {})
            cid = created["result"]["conversation"]["id"]
            await request(reader, writer, "submission.send", {
                "client_submission_id": "parity", "conversation_id": cid,
                "text": "What day is 2027-01-15 09:00?"})

            async def settled():
                while core.requests._tasks:
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(settled(), 10)
            snapshot = await request(reader, writer, "conversation.snapshot",
                                     {"conversation_id": cid})
            messages = snapshot["result"]["messages"]["items"]
            notifications = core.delivery.notifications.pending()
    [judgment] = provider.judgments
    [message] = judgment
    prefix = (
        "Current date: 2026-01-01. Tools can return facts newer than your training, so a newer "
        "date, version or event alone is not evidence of fabrication.\n\n"
    )
    content = message["content"]
    assert content.startswith(prefix) and content.count(prefix) == 1
    assert content.removeprefix(prefix) == (
        "User's task: What day is 2027-01-15 09:00?\n\nTools called: parse_time\n\n"
        "Assistant's response: It is Friday, January 15, 2027 at 9:00 AM."
    )
    ids: dict[str, str] = {}
    root = str(tmp_path)
    requests = []
    for call in provider.calls:
        record = _normalize(call, root, ids)
        record["system"] = _digest(record["system"] or "")
        record["messages"] = _digest(json.dumps(record["messages"], sort_keys=True))
        requests.append(record)
    transcript = [_normalize({key: m.get(key) for key in ("role", "text", "request_id")}, root, ids)
                  for m in messages]
    return {
        "requests": requests,
        "transcript": transcript,
        "event_kinds": sorted(set(kinds)),
        "notifications": len(notifications),
    }


async def test_off_turn_matches_desktop_master(tmp_path):
    recorded = await capture(tmp_path)
    golden = json.loads(_GOLDEN.read_text(encoding="utf-8"))
    assert recorded == golden


async def test_the_capture_is_deterministic(tmp_path):
    first = await capture(tmp_path / "a")
    second = await capture(tmp_path / "b")
    assert first == second


# Capture on a master tree: python -m tests.test_desktop_live_updates_off_parity
if __name__ == "__main__":
    import sys
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        data = asyncio.run(capture(Path(directory)))
    json.dump(data, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
