"""Odin 4.41.0's tests/test_background_task_failure_visibility.py:
the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's task reports through its publisher, not to a Discord channel.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from src.discord.background_task import (
    _execute_tool_captured,
    run_background_task,
)
from src.tools.execution_outcome import ToolFailure
from tests.desktop_adapters.carry_4410 import background_task


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # These executors keep no output store; nothing here is long enough to need one.
    monkeypatch.setattr("src.tools.runtime_delivery.deliver_runtime_result",
                        lambda _, result, **kwargs: result)


class _FakeExecutor:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    def check_permission(self, tool_name, user_id):
        return None  # allow

    async def execute(self, tool_name, tool_input, user_id=None):
        self.calls.append((tool_name, tool_input, user_id))
        return self.results.pop(0)


class _FakeSkillManager:
    def has_skill(self, name):
        return False


class TestStructuredFailureVisibility:
    async def test_invalid_bulk_import_items_preserve_validation_text(self):
        result = await _execute_tool_captured(
            "bulk_ingest_knowledge", {}, _FakeExecutor([]), _FakeSkillManager(),
            MagicMock(), None, "tester",
        )
        assert result == "items (array) is required."
        assert isinstance(result, ToolFailure)

    async def test_invalid_bulk_import_items_abort_before_next_step(self):
        store = MagicMock()
        task, _ = background_task([
            {"tool_name": "bulk_ingest_knowledge", "on_failure": "abort",
             "tool_input": {"items": "not a list"}},
            {"tool_name": "list_knowledge"},
        ])
        await run_background_task(
            task, _FakeExecutor([]), _FakeSkillManager(), knowledge_store=store,
        )
        assert task.status == "failed"
        assert [step.status for step in task.results] == ["error", "skipped"]
        assert "items (array) is required." in task.results[0].output
        store.list_sources.assert_not_called()

    async def test_failed_bulk_import_is_typed_without_changing_batch_text(self, tmp_path):
        result = await _execute_tool_captured(
            "bulk_ingest_knowledge",
            {"items": [{"type": "file", "path": str(tmp_path / "missing.md")}]},
            _FakeExecutor([]), _FakeSkillManager(), MagicMock(), None, "tester",
        )
        assert result.startswith("Bulk import: 0 succeeded, 1 failed, 0 skipped\n  [ERROR]")
        assert isinstance(result, ToolFailure)

    @pytest.mark.parametrize("policy", ["abort", "continue"])
    async def test_failed_bulk_import_respects_policy_and_audit(self, tmp_path, policy):
        store = MagicMock()
        store.list_sources.return_value = []
        audit = MagicMock(log_execution=AsyncMock())
        task, published = background_task([
            {"tool_name": "bulk_ingest_knowledge", "on_failure": policy,
             "tool_input": {"items": [{"type": "file", "path": str(tmp_path / "missing.md")}]}},
            {"tool_name": "list_knowledge"},
        ])
        await run_background_task(task, _FakeExecutor([]), _FakeSkillManager(),
                                  knowledge_store=store, audit_logger=audit)
        assert task.results[0].status == "error"
        assert "Bulk import: 0 succeeded, 1 failed" in task.results[0].output
        assert "1 failed" in audit.log_execution.await_args_list[0].kwargs["error"]
        assert task.status == ("failed" if policy == "abort" else "completed")
        assert task.results[1].status == ("skipped" if policy == "abort" else "ok")
        assert store.list_sources.called == (policy == "continue")
        assert "All 2 steps succeeded" not in " ".join(text for _, text in published)
