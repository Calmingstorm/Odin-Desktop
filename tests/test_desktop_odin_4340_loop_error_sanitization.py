"""Odin 4.32.0's loop error text (PR #823) on Desktop: neutral text in history and channel.

Odin's 4.34.0 version of the frozen case
tests/test_loop_error_sanitization.py::TestLoopManagerErrorTextSanitized::
test_history_and_channel_posts_carry_no_markup. The frozen case asserted the exception's type
name in the iteration history; Odin 4.32.0 keeps that detail in the journal only. As in the
retired frozen run (tests/desktop_adapters/final_history.py), the loop's coroutine state is
seeded by seed_neutral_callback_task: Desktop's start_loop stays closed until durable
admission, which tests/test_desktop_final_history.py pins.
"""
from __future__ import annotations

import asyncio

from src.error_presentation import INTERNAL_ERROR_TEXT
from tests.desktop_adapters.final_history import seed_neutral_callback_task


class _FakeChannel:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, text):
        self.sent.append(text)


async def test_history_and_channel_posts_carry_no_markup(monkeypatch):
    import src.tools.autonomous_loop as al

    monkeypatch.setattr(al, "MIN_INTERVAL_SECONDS", 0)
    mgr = al.LoopManager()
    channel = _FakeChannel()

    async def exploding_iteration(prompt, ch, prev_context, cancel_event):
        raise RuntimeError("<html><body>@everyone edge page</body></html>")

    loop_id = seed_neutral_callback_task(
        mgr, goal="g", channel=channel, requester_id="u1", requester_name="user",
        iteration_callback=exploding_iteration, interval_seconds=0,
        max_iterations=al.MAX_CONSECUTIVE_ERRORS + 2,
    )
    assert not loop_id.startswith("Error")
    for _ in range(200):
        info = mgr._loops.get(loop_id)
        if info is not None and info.status == "error":
            break
        await asyncio.sleep(0.05)
    info = mgr._loops[loop_id]
    assert info.status == "error"

    history = list(info._iteration_history)
    assert history, "expected error entries in iteration history"
    joined = "\n".join(history) + "\n" + "\n".join(channel.sent)
    assert "<html" not in joined.lower()
    assert "@everyone" not in joined  # neutralized by the formatter
    # Neutral text in the history and the channel; detail in the journal.
    assert any(INTERNAL_ERROR_TEXT in h for h in history)
    assert not any("RuntimeError" in h for h in history)
    assert any("stopped after" in s for s in channel.sent)
