"""Safe storage fault injection must never keep native desktop authority alive."""

import sqlite3
from unittest.mock import AsyncMock

import pytest

from src.computer.controller import ComputerController
from src.computer.models import BackendCapabilities, ComputerError, LiveSession, RequestContext
from src.computer.store import ComputerStore
from tests.test_computer_contract_r1 import Stub


@pytest.fixture
def rig(tmp_path):
    store = ComputerStore(tmp_path / "state.db", tmp_path / "evidence")
    backend = Stub()
    backend.creates_devices = False
    backend.capabilities = BackendCapabilities(
        "x11", "existing_session", "shared", "shared", "verified", "verified"
    )
    backend.input_supported = True
    backend.detach = AsyncMock(
        return_value={
            "stopped": True,
            "released": True,
            "applications_preserved": True,
            "input_revoked": True,
            "capture_revoked": True,
            "owned_devices": "not_created",
        }
    )
    controller = ComputerController(store, lambda _: backend, lambda _: True, enabled=True)
    context = RequestContext("owner", "channel", "turn", "host")
    grant = store.create_session(context, environment="existing_session")
    grant = store.set_state(grant.session_id, "active")
    live = LiveSession(backend, controller.monotonic() + 60, capabilities=backend.capabilities)
    controller._live[grant.session_id] = live
    yield store, backend, controller, context, grant, live
    store.close()


def fail_write(*args, **kwargs):
    raise sqlite3.OperationalError("stubbed unavailable persistence")


async def test_failed_stop_cannot_resume_stored_paused_grant(rig, monkeypatch):
    store, backend, controller, context, grant, live = rig
    grant = store.set_state(grant.session_id, "paused")
    backend.resume = AsyncMock()
    with monkeypatch.context() as patch:
        patch.setattr(store, "set_state", fail_write)
        with pytest.raises(ComputerError, match="cleanup_persistence_failed"):
            await controller._stop(grant.session_id, "closed")
    # The revoked live adapter refuses before turn-end resume is considered.
    with pytest.raises(ComputerError, match="grant_revoked"):
        await controller.session(
            context,
            {"operation": "resume", "session_id": grant.session_id, "generation": grant.generation},
        )
    backend.resume.assert_not_awaited()
    assert live.revoked
    await controller.close()


