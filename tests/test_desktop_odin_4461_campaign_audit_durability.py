"""Odin 4.46.1 audit failure and cancellation boundaries in Desktop."""

import asyncio
import threading
from unittest.mock import AsyncMock, patch

import pytest

from src.audit.logger import AuditLogger
from src.audit.signer import verify_log


async def test_failed_open_never_advances_signer(tmp_path):
    path = tmp_path / "audit.jsonl"
    logger = AuditLogger(str(path), hmac_key="fixture")
    await logger._persist({"seq": 1})
    predecessor = logger._signer.prev_hmac
    with patch("src.audit.logger.open", side_effect=OSError("open failure")):
        await logger._persist({"seq": 2})
    assert logger._signer.prev_hmac == predecessor
    await logger._persist({"seq": 3})
    result = await verify_log(path, "fixture")
    assert result["valid"] and result["verified"] == 2


@pytest.mark.parametrize("failure", ["write", "partial", "flush", "fsync", "close"])
async def test_uncertain_append_is_preserved_and_quarantined(tmp_path, failure):
    path = tmp_path / "audit.jsonl"
    logger = AuditLogger(str(path), hmac_key="fixture")
    await logger._persist({"seq": 1})
    predecessor = logger._signer.prev_hmac
    before = path.read_bytes()

    class FailingAppend:
        def __enter__(self):
            self.handle = path.open("a")
            return self

        def write(self, line):
            if failure == "partial":
                self.handle.write(line[:12])
            if failure in {"write", "partial"}:
                raise OSError("write outcome uncertain")
            return self.handle.write(line)

        def flush(self):
            if failure == "flush":
                raise OSError("flush outcome uncertain")
            self.handle.flush()

        def fileno(self):
            if failure == "fsync":
                raise OSError("fsync outcome uncertain")
            return self.handle.fileno()

        def __exit__(self, *args):
            self.handle.close()
            if failure == "close":
                raise OSError("close outcome uncertain")

    callback = AsyncMock()
    logger.set_event_callback(callback)
    with patch("src.audit.logger.open", return_value=FailingAppend()):
        await logger._persist({"seq": 2})
    damaged = path.read_bytes()
    assert damaged.startswith(before)
    assert logger._signer.prev_hmac == predecessor
    assert logger.durability_degraded
    assert logger.repair_required
    await logger._persist({"seq": 3})
    assert path.read_bytes() == damaged
    # Only an unsettled tail remains fenced after recreation. A complete
    # parseable tail settles the stale intent without changing existing bytes.
    reopened = AuditLogger(str(path), hmac_key="fixture")
    await reopened.initialize_chain()
    await reopened._persist({"seq": 4})
    assert reopened.repair_required == (failure == "partial")
    if failure == "partial":
        assert path.read_bytes() == damaged
    else:
        assert path.read_bytes().startswith(damaged)
        assert (await reopened.verify_integrity())["valid"]
        assert not reopened._repair_marker.exists()
    assert callback.call_count == 2
    assert callback.call_args.args[0]["audit_durability"] == "repair_required"


async def test_cancelled_append_retains_lock_until_worker_settles(tmp_path):
    path = tmp_path / "audit.jsonl"
    logger = AuditLogger(str(path), hmac_key="fixture")
    await logger._persist({"seq": 0})
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()

    def paused_open(*args, **kwargs):
        stream = open(*args, **kwargs)
        write = stream.write

        def paused_write(line):
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10)
            return write(line)

        stream.write = paused_write
        return stream

    with patch("src.audit.logger.open", side_effect=paused_open):
        first = asyncio.create_task(logger._persist({"seq": 1}))
        await asyncio.wait_for(entered.wait(), 10)
        assert logger._repair_marker.exists()
        first.cancel()
        second = asyncio.create_task(logger._persist({"seq": 2}))
        await asyncio.sleep(0)
        first.cancel()
        await asyncio.sleep(0)
        assert first.cancelled() and not second.done() and logger._persist_lock.locked()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        await second
    result = await verify_log(path, "fixture")
    assert result["valid"] and result["verified"] == 3
    assert not logger._repair_marker.exists()
