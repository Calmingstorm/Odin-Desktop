"""Pins for the durable turn-state store (src/turn_state/store.py).

The load-bearing properties, each from the settled design:
- three-part write fencing (generation, revision, lease token);
- heartbeats extend the lease but never advance last_progress_at and never
  bump the revision;
- boot sweep: stale ACTIVE turns suspend, in-flight ops become
  OUTCOME_UNKNOWN (never rerun);
- three TTL clocks, with OUTCOME_UNKNOWN ledger rows never auto-expiring;
- terminal payload compaction (tombstones keep identity + ledger).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import src.turn_state.store as store_module
from src.turn_state import (
    TurnKey,
    TurnStateStore,
    TurnStatus,
)

KEY = TurnKey(source="discord", channel_id="c1", message_id="m1")


class _StoreClock:
    """Controllable UTC clock for store expiry and lease assertions."""

    def __init__(self, now: float = 1_700_000_000.0):
        self.now = now

    def time(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def store_clock(monkeypatch):
    clock = _StoreClock()
    monkeypatch.setattr(store_module, "time", SimpleNamespace(time=clock.time))
    return clock


@pytest.fixture
def store(tmp_path):
    s = TurnStateStore(tmp_path / "turns.sqlite3", blob_dir=tmp_path / "blobs")
    yield s
    s.close()


def _admit(store, key=KEY):
    lease, disposition = store.admit_turn_sync(
        key,
        guild_id="g1",
        user_id="u1",
        content_digest="digest",
        code_version="test",
        prompt_policy_hash="pp",
        tool_catalog_hash="tc",
        session_snapshot={"messages": 3},
    )
    assert disposition == "admitted"
    assert lease is not None
    return lease


def _row(store, key=KEY, cols="status, revision, payload, last_progress_at"):
    return store._conn.execute(
        f"SELECT {cols} FROM turns WHERE source=? AND channel_id=? AND message_id=?",
        [key.source, key.channel_id, key.message_id],
    ).fetchone()


class TestTtlSweep:
    def _age(self, store, key, *, progress_age_s, store_clock):
        store._conn.execute(
            "UPDATE turns SET last_progress_at=? WHERE message_id=?",
            [store_clock.time() - progress_age_s, key.message_id],
        )
        store._conn.commit()


    def test_private_audio_checkpoint_does_not_survive_resume_expiry(self, store, store_clock):
        from src.audio.checkpoint import FIELD

        lease = _admit(store)
        store.suspend_sync(lease, {"fields": {"messages": [{"content": [
            {"type": "text", FIELD: [{"observation": "private notes"}]},
        ]}]}})
        self._age(store, KEY, progress_age_s=25 * 3600, store_clock=store_clock)
        out = store.ttl_sweep_sync()
        assert out["expired_turns"] == 1
        assert _row(store, cols="status, payload, payload_digest") == (
            TurnStatus.TERMINAL_EXPIRED, None, None,
        )


def _legacy_turns_ddl_without_payload_digest() -> str:
    """Minimal pre-round-6 schema used to pin the additive migration."""
    return """
    CREATE TABLE turns (
        source TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        turn_generation TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 0,
        lease_token TEXT,
        lease_expires_at REAL,
        status TEXT NOT NULL,
        recovery_deadline_utc REAL,
        last_progress_at REAL NOT NULL,
        created_at REAL NOT NULL,
        suspended_at REAL,
        guild_id TEXT,
        user_id TEXT,
        content_digest TEXT,
        code_version TEXT,
        schema_version INTEGER NOT NULL,
        prompt_policy_hash TEXT,
        tool_catalog_hash TEXT,
        session_snapshot TEXT,
        payload TEXT,
        PRIMARY KEY (source, channel_id, message_id)
    );
    CREATE TABLE operations (
        source TEXT NOT NULL,
        channel_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        turn_generation TEXT NOT NULL,
        generation_seq INTEGER NOT NULL,
        tool_call_id TEXT NOT NULL,
        state TEXT NOT NULL,
        tool_name TEXT NOT NULL,
        iteration INTEGER,
        effect_fingerprint TEXT,
        result TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        PRIMARY KEY (source, channel_id, message_id, turn_generation,
                     generation_seq, tool_call_id)
    );
    """


