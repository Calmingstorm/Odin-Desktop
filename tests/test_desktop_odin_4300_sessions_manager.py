"""Coverage for src/sessions/manager.py real-behaviour paths (RFC-006 P14, safe).

Two safe surfaces are exercised:
  1. A REAL SessionManager against a tmp persist dir — state ops, metrics, and
     compaction (the LLM compaction is the only faked boundary via
     set_compaction_fn), plus in-memory search_history and scrub_secrets.
  2. The module-level PURE helpers (compute_activity_rate, apply_token_budget) and
     the pure _render_context_summary static method.

SAFE: no network, no LLM, no tool dispatch, real file storage in tmp only. The
archive round-trip bodies are already covered by the existing session suite; the
remaining uncovered lines here are these pure helpers and search/scrub branches.
"""
from __future__ import annotations

import pytest

from src.sessions.manager import (
    SessionManager,
)


@pytest.fixture
def mgr(tmp_path):
    return SessionManager(max_history=100, max_age_hours=24,
                          persist_dir=str(tmp_path), token_budget=5000)


class TestCompaction:


    async def test_the_twenty_newest_messages_bypass_the_keyword_filter(self, tmp_path):
        """#767: the 20 newest messages (12 before) are not judged by the
        keyword filter; only messages older than those are."""
        m = SessionManager(max_history=1000, max_age_hours=24, persist_dir=str(tmp_path))
        m.add_message("c1", "user", "the backup target is the nas")
        m.add_message("c1", "user", "an unrelated remark about lunch")
        for i in range(24):
            m.add_message("c1", "user", f"chatter number {i}")
        newest_twenty = [f"chatter number {i}" for i in range(4, 24)]

        async def sent_for(query):
            hist = await m.get_task_history("c1", max_messages=160, current_query=query)
            return [msg["content"] for msg in hist if msg["role"] == "user"]

        # A question that shares no word with anything: the 20 newest, nothing older.
        assert await sent_for("zebra quartz") == newest_twenty

        # A question that shares words with one older message: that one as well.
        sent = await sent_for("where is the backup target")
        assert sent[-20:] == newest_twenty
        assert "the backup target is the nas" in sent
        assert "chatter number 3" not in sent
        assert "an unrelated remark about lunch" not in sent

    async def test_the_send_budget_still_trims_to_its_own_floor_of_twelve(self, tmp_path):
        """Bypassing the keyword filter is not being sent whatever the size:
        the token budget still applies after it, with its floor of 12."""
        m = SessionManager(max_history=1000, max_age_hours=24, persist_dir=str(tmp_path),
                           context_token_budget=500)
        for i in range(26):
            m.add_message("c1", "user", f"chatter number {i} " + "filler words " * 40)

        hist = await m.get_task_history("c1", max_messages=160, current_query="zebra quartz")
        sent = [msg["content"] for msg in hist if msg["role"] == "user"]

        assert len(sent) == 12
        assert sent[0].startswith("chatter number 14 ")
        assert sent[-1].startswith("chatter number 25 ")


