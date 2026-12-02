"""Edges of Odin 4.27.x engine code that Desktop's selection does not otherwise reach.

- The computer lifecycle forwards a turn's outcome to its service (completed pauses,
  anything else stops) and retires only that turn's watchers, even if the service fails.
  Odin's own case builds his Discord-shaped Config; this is its Desktop form.
- The store's dispatch accounting refuses an unreserved action and rolls back a refund
  that would make the action count negative; a reconciliation probe records a runtime
  only for the exact quarantined grant.
- The strict tool adapter refuses a catalog that names one tool twice, and an operation's
  refinement keeps the nested base type it refines.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.computer.manager import ComputerLifecycle
from src.computer.models import ComputerError, RequestContext
from src.computer.store import ComputerStore
from src.config.schema import Config
from src.llm.strict_tool_adapter import compile_catalog


@pytest.mark.asyncio
@pytest.mark.parametrize("completed", [True, False])
@pytest.mark.parametrize("failure", [False, True])
async def test_the_turn_outcome_is_forwarded_and_only_its_watchers_retire(completed, failure):
    manager = ComputerLifecycle(SimpleNamespace(config=Config()))
    finish = AsyncMock(side_effect=RuntimeError("fixture-cleanup") if failure else None)
    manager._service = SimpleNamespace(finish_turn=finish)
    st = SimpleNamespace(user_id=42, _req_id=73)
    matched = ("42", "current-channel", "73")
    other_turn = ("42", "current-channel", "74")
    other_owner = ("43", "current-channel", "73")
    started = asyncio.Event()

    async def watch():
        started.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(watch())
    await asyncio.wait_for(started.wait(), timeout=1)
    manager._watchers = {matched: task, other_turn: None, other_owner: None}
    manager._web_grants = dict.fromkeys(manager._watchers, lambda: True)
    try:
        if failure:
            with pytest.raises(RuntimeError, match="fixture-cleanup"):
                await manager.finish_turn(st, completed=completed)
        else:
            await manager.finish_turn(st, completed=completed)
        if completed:
            finish.assert_awaited_once_with(st)
        else:
            finish.assert_awaited_once_with(st, completed=False)
        assert task.cancelled()
        assert set(manager._watchers) == {other_turn, other_owner}
        assert set(manager._web_grants) == {other_turn, other_owner}
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def store(tmp_path):
    store = ComputerStore(tmp_path / "state.db", tmp_path / "evidence", clock=lambda: 1000.0)
    yield store
    store.close()


def active(store):
    context = RequestContext("owner", "channel", "turn", "localhost")
    grant = store.create_session(context, environment="existing_session")
    return store.set_state(grant.session_id, "active")


def budget(store, grant, action_id):
    row = store.db.execute("SELECT result FROM receipts WHERE session_id=? AND action_id=?",
                           (grant.session_id, action_id)).fetchone()
    return json.loads(row[0]).get("_dispatch_budget")


def test_an_unreserved_action_is_never_charged(store):
    grant = active(store)
    with pytest.raises(ComputerError, match="action_not_reserved"):
        store.charge_dispatch(grant, "never-reserved", 10)
    assert store.get_session(grant.session_id).actions == 0


def test_a_refund_that_would_go_negative_rolls_back_and_stays_charged(store):
    grant = active(store)
    store.begin_action(grant, "a", "hash", 10)
    store.charge_dispatch(grant, "a", 10)
    assert budget(store, grant, "a") == "charged"
    # Accounting that no longer matches its charge is refused, never silently fixed.
    store.db.execute("UPDATE sessions SET actions=0 WHERE session_id=?", (grant.session_id,))
    evidence = {"status": "unavailable", "injected": False, "released": True, "sent": False}
    with pytest.raises(ComputerError, match="invalid_dispatch_accounting"):
        store.refund_no_dispatch(grant.session_id, "a", evidence)
    assert budget(store, grant, "a") == "charged"
    assert store.get_session(grant.session_id).actions == 0


def test_a_reconciliation_runtime_is_recorded_only_for_the_exact_quarantined_grant(store):
    grant = active(store)
    descriptor = dict(version=1, session_id=grant.session_id,
                      boot_id="12345678-1234-1234-1234-123456789abc", launch_pending=False,
                      kind="processes", no_persistent_devices=True, input_was_enabled=False,
                      processes=[])
    with pytest.raises(ComputerError, match="grant_revoked"):
        store.record_reconciliation_runtime(grant, descriptor)
    assert store.runtime_descriptor(grant.session_id) is None


def test_a_catalog_naming_one_tool_twice_is_refused():
    tool = {"name": "echo_twice", "description": "x",
            "input_schema": {"type": "object", "properties": {}}}
    with pytest.raises(ValueError, match="duplicate tool echo_twice"):
        compile_catalog([tool, dict(tool)])


def test_an_operation_refinement_keeps_the_nested_base_type():
    """Odin 4.27.0's per-operation call shapes refine `expect.type` with an enum while its
    string type lives in the shared property: the refinement keeps both."""
    from src.llm.strict_tool_adapter import _refine_schema

    base = {"type": "object", "properties": {"expect": {
        "type": "object", "properties": {"type": {"type": "string"}}}}}
    override = {"properties": {"expect": {"properties": {"type": {"enum": ["visual_change"]}}}}}
    refined = _refine_schema(base, override)
    assert refined["properties"]["expect"]["properties"]["type"] == {
        "type": "string", "enum": ["visual_change"]}
    assert refined["properties"]["expect"]["type"] == "object"
    # The shared definition is never mutated by one operation's refinement.
    assert base["properties"]["expect"]["properties"]["type"] == {"type": "string"}
