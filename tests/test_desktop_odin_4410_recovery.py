"""Odin 4.41.0's tests/test_recovery.py: the cases his 4.37.0 to 4.41.0 changed or added."""

from __future__ import annotations

import pytest

from src.tools.recovery import classify_error


class TestClassifyError:
    @pytest.mark.parametrize("status", [202, 403, 429, 500, 503])
    def test_search_status_does_not_trigger_recovery(self, status):
        text = (
            "Error: the search engine refused this search with a bot check "
            "(HTTP status 202). Do not retry immediately."
            if status == 202 else f"Error: web search failed (HTTP status {status})."
        )
        assert classify_error(text) is None

    def test_search_transient_connection_uses_existing_retry(self):
        from src.tools.recovery import decide_recovery_action

        category = classify_error("Error: web search network failure: Connection refused")
        assert decide_recovery_action(tool_name="web_search", category=category).action == "retry"
