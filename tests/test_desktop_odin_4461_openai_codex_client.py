"""Odin #950: exercise the same account selection route as Codex requests."""

import json

from src.llm.codex_auth import CodexAuthPool
from src.llm.codex_throttle import ThrottleRoute
from tests.test_openai_codex_client import _BareAuth, _client


class TestAuthAdapters:
    async def test_bare_auth_adapters(self):
        auth = _BareAuth()
        c = _client(auth)
        route = ThrottleRoute(c.recovery_policy().deadline_seconds)
        assert await route.after_rotation(c.auth) == ("tok", "acct", 0)
        assert await c._token_for(0) == ("tok", "acct")
        await c._mark_limited(0)
        assert auth.marked
        assert await c._mark_auth_failed(0) is False
        assert await c._force_refresh(0, "stale") is True and auth.refreshed

    async def test_pool_auth_adapters(self, tmp_path):
        p = tmp_path / "c.json"
        p.write_text(json.dumps([
            {"access_token": f"a{i}", "refresh_token": f"r{i}", "expires_at": 9_999_999_999,
             "account_id": str(i)}
            for i in range(2)
        ]))
        c = _client(CodexAuthPool(str(p)))
        route = ThrottleRoute(c.recovery_policy().deadline_seconds)
        assert await route.after_rotation(c.auth) == ("a0", "0", 0)
        tok1, _ = await c._token_for(1)
        assert tok1 == "a1"
        await c._mark_limited(0)
        assert await c._mark_auth_failed(1) is True
