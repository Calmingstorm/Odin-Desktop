"""Odin 4.46.1 reverse readers use the size captured with the descriptor."""

import src.audit.logger as logger_mod
from src.audit.logger import AuditLogger, _iter_lines_reverse
from tests.test_audit_reverse_reader import _entry, _write_lines


class TestCollectMatchesReverse:
    async def test_stops_reading_at_the_limit(self, tmp_path, monkeypatch):
        p = tmp_path / "audit.jsonl"
        _write_lines(p, [_entry(i) for i in range(50)])
        consumed = []
        real = _iter_lines_reverse

        def counting(path, **kwargs):
            async def gen():
                async for raw in real(path, **kwargs):
                    consumed.append(raw)
                    yield raw
            return gen()

        monkeypatch.setattr(logger_mod, "_iter_lines_reverse", counting)
        logger = AuditLogger(path=str(p))
        got = await logger.search(limit=3)
        assert [e["seq"] for e in got] == [49, 48, 47]
        assert len(consumed) == 3


class TestStableGenerationSnapshot:
    async def test_rotation_between_generation_reads_neither_duplicates_nor_omits(
        self, tmp_path, monkeypatch,
    ):
        base = tmp_path / "audit.jsonl"
        _write_lines(base.with_name("audit.jsonl.1"), [_entry(i) for i in range(0, 4)])
        _write_lines(base, [_entry(i) for i in range(4, 8)])
        logger = AuditLogger(path=str(base), max_files=3)
        real = _iter_lines_reverse
        calls = 0

        def rotate_after_current_opened(path, **kwargs):
            async def gen():
                nonlocal calls
                async for raw in real(path, **kwargs):
                    yield raw
                calls += 1
                if calls == 1:
                    base.with_name("audit.jsonl.1").rename(base.with_name("audit.jsonl.2"))
                    base.rename(base.with_name("audit.jsonl.1"))
                    _write_lines(base, [_entry(i) for i in range(8, 10)])
            return gen()

        monkeypatch.setattr(logger_mod, "_iter_lines_reverse", rotate_after_current_opened)
        got = await logger.search(limit=8)
        assert [entry["seq"] for entry in got] == [7, 6, 5, 4, 3, 2, 1, 0]


class TestReadSideFailureCoverage:
    async def test_collect_logs_snapshot_read_error_and_closes_handle(
        self, tmp_path, monkeypatch,
    ):
        base = tmp_path / "audit.jsonl"
        _write_lines(base, [_entry(0)])
        logger = AuditLogger(path=str(base))
        handle = open(base, "rb")
        stat = base.stat()

        async def snapshot():
            return [(handle, stat)]

        async def broken(_fd, *, size):
            raise OSError("read failed")
            yield b"unreachable"

        monkeypatch.setattr(logger, "_open_read_snapshot", snapshot)
        monkeypatch.setattr(logger_mod, "_iter_lines_reverse", broken)
        assert await logger.search(limit=1) == []
        assert handle.closed
