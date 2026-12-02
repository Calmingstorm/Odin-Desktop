"""In-process controller authority and evidence regressions, without desktop I/O."""
from unittest.mock import AsyncMock

import pytest

from src.computer.controller import ComputerController
from src.computer.models import RequestContext
from src.computer.store import ComputerStore
from tests.test_computer_contract_r1 import Stub


@pytest.fixture
async def rig(tmp_path):
    backend = Stub()
    store = ComputerStore(tmp_path / 'db', tmp_path / 'evidence')
    ctx = RequestContext('owner', 'channel', 'turn', 'host')
    controller = ComputerController(store, lambda _: backend, AsyncMock(return_value=True),
                                    enabled=True)
    try:
        yield controller, backend, store, ctx
    finally:
        await controller.close()
        store.close()


async def test_deadline_revokes_owned_session(rig):
    controller, backend, store, ctx = rig
    grant = await controller.session(ctx, {'operation': 'start', 'app': 'profile'})
    controller._live[grant['session_id']].deadline = controller.monotonic() - 1
    await controller._deadline(grant['session_id'], 0)
    assert store.get_session(grant['session_id']).state == 'cancelled'
    assert backend.stopped
