"""Desktop's fixtures for carried Odin suites; tests/conftest.py keeps Odin v4.13.0's bytes.

Odin 4.33.0 (PR #835) added audio_worker_available to his tests/conftest.py. Desktop's copy stays
frozen (maintenance/test-plan.json pins its bytes), so the fixture lives in this rootdir conftest,
which pytest loads for every test below it.
"""
import pytest


@pytest.fixture
def audio_worker_available(monkeypatch):
    """These tests exercise routing and mock media, not the host sandbox."""
    from src.audio import _capability

    async def available_async():
        return True

    monkeypatch.setattr(_capability, "available", lambda: True)
    monkeypatch.setattr(_capability, "available_async", available_async)
