"""Durable no-replay and rollback against real temporary SQLite and files."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from src.computer.models import ComputerError, RequestContext
from src.computer.store import ComputerStore


@pytest.fixture
def rig(tmp_path):
    now = [1000.0]
    store = ComputerStore(tmp_path / "state.db", tmp_path / "evidence", clock=lambda: now[0])
    context = RequestContext("owner", "channel", "turn", "localhost")
    grant = store.create_session(context, environment="existing_session")
    grant = store.set_state(grant.session_id, "active")
    yield store, grant, context, now
    store.close()


def provenance():
    return {
        "pid": 123,
        "uid": 1000,
        "start_ticks": 456,
        "exe_basename": "drawing",
        "exe_identity": [1, 2],
        "cmdline_digest": "a" * 64,
        "trusted_executable": True,
        "wm_class": "Drawing",
        "script_identity": None,
    }


def test_sequence_reservation_survives_reopen_without_replaying(tmp_path, rig):
    store, grant, _, _ = rig
    identity = provenance()
    steps = [("first", "h1"), ("second", "h2")]
    assert store.begin_sequence(grant, "plan", "hash", steps, 2, provenance=identity) is None
    assert store.get_session(grant.session_id).actions == 0
    store.charge_dispatch(grant, "first", 2)
    identity["exe_identity"][0] = 999
    completed = store.finish_action(grant.session_id, "first", {"status": "verified"})
    assert completed["application_provenance"] == provenance()
    store.charge_dispatch(grant, "second", 2)
    reopened = ComputerStore(tmp_path / "state.db", tmp_path / "evidence")
    try:
        receipt = reopened.begin_sequence(grant, "plan", "hash", steps, 2)
        assert receipt["status"] == "unknown"
        assert receipt["reason"] == "pending_no_replay"
        assert receipt["verification"]["steps"][0] == completed
        assert receipt["verification"]["steps"][1]["reason"] == "pending_no_replay"
        assert reopened.get_session(grant.session_id).actions == 2
        reopened.recover()
        recovered = reopened.get_session(grant.session_id)
        assert recovered.state == "quarantined"
        assert (recovered.generation, recovered.consent_generation) == (2, 2)
        receipt = reopened.begin_sequence(grant, "plan", "hash", steps, 0)
        assert receipt["reason"] == "controller_lost"
        assert receipt["verification"]["steps"][0] == completed
        assert receipt["verification"]["steps"][1]["reason"] == "controller_lost"
        assert reopened.get_session(grant.session_id).actions == 2
        reopened.recover()
        assert reopened.get_session(grant.session_id) == recovered
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "steps", [[], [("plan", "h")], [("a", "h"), ("a", "h2")], [(str(i), "h") for i in range(17)]]
)
def test_invalid_sequence_does_not_spend_budget_or_reserve_ids(rig, steps):
    store, grant, _, _ = rig
    with pytest.raises(ComputerError, match="invalid_sequence"):
        store.begin_sequence(grant, "plan", "hash", steps, 100)
    assert store.get_session(grant.session_id).actions == 0
    assert store.db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
    assert not store.db.in_transaction


@pytest.mark.parametrize("invalidity", ["generation", "paused", "expiry"])
def test_sequence_admission_is_atomic(rig, invalidity):
    store, grant, _, now = rig
    maximum = 2
    if invalidity == "generation":
        grant = replace(grant, generation=999)
    elif invalidity == "paused":
        store.set_state(grant.session_id, "paused")
    elif invalidity == "expiry":
        now[0] = grant.expires_at
    else:
        maximum = 1
    with pytest.raises(ComputerError, match="grant_revoked_or_limit"):
        store.begin_sequence(grant, "plan", "hash", [("a", "1"), ("b", "2")], maximum)
    assert store.get_session(grant.session_id).actions == 0
    assert store.receipt(grant.session_id, "plan", "hash") is None
    assert store.receipt(grant.session_id, "a", "1") is None


def test_reserved_step_and_envelope_conflicts_cannot_alias_input(rig):
    store, grant, _, _ = rig
    store.begin_action(grant, "taken", "original", 10)
    store.charge_dispatch(grant, "taken", 10)
    with pytest.raises(ComputerError, match="action_id_conflict"):
        store.begin_sequence(grant, "plan", "hash", [("fresh", "f"), ("taken", "t")], 10)
    assert store.receipt(grant.session_id, "fresh", "f") is None
    assert store.get_session(grant.session_id).actions == 1
    assert store.begin_action(grant, "taken", "original", 1)["reason"] == "pending_no_replay"
    with pytest.raises(ComputerError, match="action_id_conflict"):
        store.begin_sequence(grant, "taken", "changed", [("fresh", "f")], 10)
    assert store.get_session(grant.session_id).actions == 1


def test_two_connections_reserve_shared_step_once(tmp_path, rig):
    store, grant, _, _ = rig
    other = ComputerStore(tmp_path / "state.db", tmp_path / "evidence", clock=store.clock)
    barrier = Barrier(2)

    def reserve(connection, action):
        barrier.wait(timeout=5)
        try:
            return connection.begin_sequence(grant, action, action, [("shared", "s")], 10)
        except ComputerError as exc:
            return str(exc)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [
                pool.submit(reserve, connection, action)
                for connection, action in [(store, "left"), (other, "right")]
            ]
            outcomes = [future.result(timeout=10) for future in futures]
        assert outcomes.count(None) == 1
        assert outcomes.count("action_id_conflict") == 1
        assert store.get_session(grant.session_id).actions == 0
        assert store.db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 2
    finally:
        other.close()


def test_recovery_rollback_does_not_publish_partial_unknown_receipts(rig):
    store, grant, _, _ = rig
    store.begin_action(grant, "a", "h", 10)
    store.charge_dispatch(grant, "a", 10)
    store.db.execute("""CREATE TRIGGER reject_recovery BEFORE UPDATE ON sessions
        WHEN NEW.state='quarantined' BEGIN SELECT RAISE(ABORT, 'recovery fault'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="recovery fault"):
        store.recover()
    assert store.get_session(grant.session_id) == replace(grant, actions=1)
    assert store.receipt(grant.session_id, "a", "h")["reason"] == "pending_no_replay"
    assert store.db.execute("SELECT status FROM receipts").fetchone()[0] == "pending"
    store.db.execute("DROP TRIGGER reject_recovery")
    store.recover()
    assert store.receipt(grant.session_id, "a", "h")["reason"] == "controller_lost"


def test_frames_roll_over_the_session_cap_oldest_first(rig, monkeypatch):
    """2026-11-01: a long painting session stalled once its frames hit 64 MiB."""
    store, grant, context, _ = rig
    monkeypatch.setattr("src.computer.store.SESSION_MAX_BYTES", 10)
    first = store.put_evidence(grant.session_id, b"aaaa")
    second = store.put_evidence(grant.session_id, b"bbbb")
    third = store.put_evidence(grant.session_id, b"cccc")
    with pytest.raises(ComputerError, match="evidence_unavailable"):
        store.read_evidence(context, first)
    assert store.read_evidence(context, second)[0] == b"bbbb"
    assert store.read_evidence(context, third)[0] == b"cccc"
    assert sorted(p.name for p in store.evidence_path.iterdir()) == sorted([second, third])


def test_global_cap_retires_the_oldest_frames_of_any_session(rig, monkeypatch):
    store, grant, context, _ = rig
    monkeypatch.setattr("src.computer.store.GLOBAL_MAX_BYTES", 10)
    oldest = store.put_evidence(grant.session_id, b"aaaa")
    store.set_state(grant.session_id, "closed")  # one active session per host
    other = store.create_session(context, environment="existing_session")
    kept = store.put_evidence(other.session_id, b"bbbb")
    newest = store.put_evidence(other.session_id, b"cccc")
    with pytest.raises(ComputerError, match="evidence_unavailable"):
        store.read_evidence(context, oldest)
    assert store.read_evidence(context, kept)[0] == b"bbbb"
    assert store.read_evidence(context, newest)[0] == b"cccc"


def test_exports_are_never_evicted_to_make_room_for_frames(rig, monkeypatch):
    store, grant, context, _ = rig
    monkeypatch.setattr("src.computer.store.SESSION_MAX_BYTES", 10)
    export = store.put_evidence(grant.session_id, b"x" * 8, kind="export", name="drawing.png")
    with pytest.raises(ComputerError, match="evidence_quota"):
        store.put_evidence(grant.session_id, b"frame")
    assert store.read_evidence(context, export)[0] == b"x" * 8


def test_failed_frame_write_keeps_the_frames_it_would_have_evicted(rig, monkeypatch):
    store, grant, context, _ = rig
    monkeypatch.setattr("src.computer.store.SESSION_MAX_BYTES", 10)
    old = store.put_evidence(grant.session_id, b"aaaa")
    newer = store.put_evidence(grant.session_id, b"bbbb")
    store.db.execute("""CREATE TRIGGER reject_evidence BEFORE INSERT ON evidence
        BEGIN SELECT RAISE(ABORT, 'evidence fault'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="evidence fault"):
        store.put_evidence(grant.session_id, b"cccc")
    assert store.read_evidence(context, old)[0] == b"aaaa"
    assert store.read_evidence(context, newer)[0] == b"bbbb"
    assert sorted(p.name for p in store.evidence_path.iterdir()) == sorted([old, newer])


