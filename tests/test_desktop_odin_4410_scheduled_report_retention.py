"""Odin 4.41.0's tests/test_scheduled_report_retention.py on Desktop's stored reports.

A scheduled report is parsed from the check's complete output, never from its delivery preview.
Rendering and paging a stored report are covered by tests/test_desktop_reports.py.
"""
import json
from unittest.mock import AsyncMock

import pytest

from src.discord.scheduled_report import PAGINATED_EMBED_V1
from src.scheduler.scheduler import NonRetryableScheduleError
from tests.desktop_adapters.carry_4410 import CONVERSATION, OWNER
from tests.test_desktop_odin_4410_workflow_retained_output import executor, handlers


@pytest.mark.parametrize("unavailable", [False, True])
async def test_report_from_retained_output(tmp_path, unavailable):
    pages = [{"title": f"Page {i}", "description": str(i) * 3400} for i in range(4)]
    raw = json.dumps({"format": PAGINATED_EMBED_V1, "pages": pages})
    assert len(raw) > 12000
    ex = executor(tmp_path)
    ex._handle_run_command = AsyncMock(return_value=(raw, 0))
    if unavailable:
        ex._ensure_output_store().per_result_bytes = 100
    published, reports = [], []

    async def publish_report(_message, report_format, output, tool_name):
        reports.append((report_format, output, tool_name))

    h = handlers(ex, published, publish_report=publish_report)
    check = {"id": "s1", "action": "check", "description": "fixture", "channel_id": CONVERSATION,
             "tool_name": "run_command", "tool_input": {"command": "inert"},
             "report_format": PAGINATED_EMBED_V1, "requester_id": OWNER}
    if unavailable:
        with pytest.raises(NonRetryableScheduleError, match="full output unavailable"):
            await h._on_scheduled_task(check)
        assert "full output unavailable" in published[-1] and not reports
    else:
        await h._on_scheduled_task(check)
        assert reports == [(PAGINATED_EMBED_V1, raw, "run_command")] and not published
    ex._handle_run_command.assert_awaited_once()
