"""Retry an unreadable tail on Odin 4.46.1's synchronous disk worker."""

from unittest.mock import patch

from src.audit.logger import AuditLogger


async def test_unreadable_tail_degrades_without_inventing_append_intent(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text('{"seq": 1}\n')
    before = path.read_bytes()
    logger = AuditLogger(str(path), hmac_key="fixture")
    with patch("src.audit.logger.open", side_effect=OSError("unreadable")):
        await logger._persist({"seq": 2})
    assert logger.durability_degraded and not logger.repair_required
    assert not logger._repair_marker.exists() and path.read_bytes() == before
    await logger._persist({"seq": 3})
    assert (await logger.verify_integrity())["valid"]
