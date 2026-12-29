"""Desktop #950: real keyring pool and client, disposable profile and scripted HTTP."""
from unittest.mock import AsyncMock

import pytest

from src.desktop.management import MethodError
from src.llm.errors import CodexThrottleError, LLMRateLimitError
from src.llm.recovery import RecoveryPolicy
from tests import test_desktop_providers as providers
from tests.test_codex_reliability import FakeResp, _sse
from tests.test_codex_throttle import _limited, _wire
from tests.test_desktop_codex_quota_recovery import QUOTA_BODY

graph = providers.graph
forbid_real_network = providers.forbid_real_network


@pytest.fixture
def candidate(graph, monkeypatch, tmp_path):
    monkeypatch.setattr("src.llm.account_key.DEFAULT_KEY_PATH", tmp_path / "key.secret")
    settings, accounts, owner, _ = graph
    providers.credentials(settings)
    config = settings.config
    config.openai_codex.enabled = True
    config.openai_codex.retry.max_retries = 1
    config.llm_provider.model = "gpt-6.1-sol"
    config.openai_codex.auxiliary.enabled = True
    config.openai_codex.auxiliary.model = "gpt-6-luna"
    owner._recovery_policy_source = lambda: RecoveryPolicy(
        deadline_seconds=config.llm_recovery.generation_deadline_seconds,
    )
    change = owner._prepare_graph(config, {"codex"}, strict_aux=True)
    config.llm_recovery.generation_deadline_seconds = 30
    return accounts, change


async def test_qualification_uses_live_deadline_before_publication(candidate, monkeypatch):
    _, change = candidate
    calls = _wire(change.auxiliary.aux_client, _limited(60))
    waits = AsyncMock()
    monkeypatch.setattr("src.llm.codex_throttle.sleep", waits)
    with pytest.raises(MethodError, match="CodexThrottleError"):
        await change.apply()
    assert not change.committed and len(calls) == 1
    waits.assert_not_awaited()


async def test_background_fallback_cannot_spend_the_same_budget_twice(candidate, monkeypatch):
    _, change = candidate
    aux = change.auxiliary
    cheap = _wire(aux.aux_client, _limited(20), FakeResp(503))
    primary = _wire(aux.primary_client, _limited(20))
    waits = AsyncMock()
    monkeypatch.setattr("src.llm.codex_throttle.sleep", waits)
    try:
        with pytest.raises(CodexThrottleError):
            await aux.chat([], "", task="compaction")
        assert len(cheap) == 2 and len(primary) == 1
        waits.assert_awaited_once()
    finally:
        await change.rollback()


@pytest.mark.parametrize("response", ["http", "stream", "quota"])
async def test_only_real_quota_refusal_reports_a_bare_limit(candidate, response):
    accounts, change = candidate
    client = change.clients["codex"]
    headers = {"x-codex-rate-limit-reached-type": "primary", "Retry-After": "99999"}
    if response == "stream":
        reply = FakeResp(200, headers=headers, sse_lines=_sse([{
            "type": "response.failed", "response": {"error": {"code": "slow_down"}},
        }]))
    else:
        reply = FakeResp(429, headers=headers, body=QUOTA_BODY if response == "quota" else b"")
    calls = _wire(client, reply)
    try:
        with pytest.raises(LLMRateLimitError if response == "quota" else CodexThrottleError):
            await client.chat([], "")
        assert len(calls) == 1
        row, = (await accounts.handle("codex.accounts.list", {}))["accounts"]
        assert row["limit_reached"] is (response == "quota")
    finally:
        await change.rollback()


@pytest.mark.parametrize("newer", ["unchanged", "reading", "removed"])
async def test_pending_bare_limit_never_overwrites_newer_evidence(candidate, newer):
    accounts, change = candidate
    client = change.clients["codex"]
    tracker = accounts.pool.quota
    key = accounts.pool._quota_key(0)
    window = {"x-codex-primary-window-minutes": "300"}
    previous = tracker.record_headers(key, {**window, "x-codex-primary-used-percent": "14"})
    assert previous.primary.used_percent == 14
    try:
        response = FakeResp(429, headers={"x-codex-rate-limit-reached-type": "primary"})
        async with client._capture_quota(response, accounts.pool.get_account_id()):
            assert tracker.snapshot_for(key) is previous
            if newer == "reading":
                tracker.record_headers(key, {**window, "x-codex-primary-used-percent": "29"})
            elif newer == "removed":
                tracker.forget_missing([])
        snapshot = tracker.snapshot_for(key)
        if newer == "removed":
            assert snapshot is None
        elif newer == "reading":
            assert snapshot.primary.used_percent == 29
        else:
            assert snapshot.limit_reached_type == "primary"
    finally:
        await change.rollback()
