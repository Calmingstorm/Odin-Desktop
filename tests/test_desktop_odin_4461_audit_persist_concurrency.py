"""Persistence lock and rotation across Odin 4.46.1 audit batches."""

import asyncio

from src.audit.logger import AuditLogger
from tests.test_audit_persist_concurrency import _hammer


class TestPersistLock:
    async def test_lock_is_load_bearing(self, tmp_path):
        # One burst now shares an append, so hold the lock across two groups
        # and prove that neither group can start ahead of the reader.
        logger = AuditLogger(path=str(tmp_path / "audit.jsonl"), hmac_key="k")
        async with logger._persist_lock:
            task = asyncio.create_task(_hammer(logger, 80))
            for _ in range(4):
                await asyncio.sleep(0)
            assert logger._pending and len(logger._pending[0]) == 16
            assert not logger.path.exists()
        await task
        res = await logger.verify_integrity()
        assert res["valid"] and res["verified"] == 80


class TestRotationUnderLock:
    async def test_rotation_first_entry_still_verifies(self, tmp_path):
        logger = AuditLogger(path=str(tmp_path / "audit.jsonl"), hmac_key="k",
                             max_bytes=200, max_files=3)
        await _hammer(logger, 20)
        await _hammer(logger, 20)
        res = await logger.verify_integrity()
        assert res["valid"] is True
        assert (tmp_path / "audit.jsonl.1").exists()
