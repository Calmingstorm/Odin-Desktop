"""Chat and loop emergency overflow recovery (campaign phase 4, §§7-9).

Pins the two new surfaces' rescue contracts: only the structural overflow
class enters rescue; compression is boundary-aware; the durability sequence
runs BEFORE the resend and a blocked write blocks the retry; a resumed
generation continues at the NEXT rung with its persisted identity facts;
latches publish only on server acceptance and scope per-surface.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from src.discord.channel_state import ChannelStateRegistry
from src.discord.response_guards import StuckLoopTracker
from src.discord.tool_loop import CHAT_POLICY, ToolLoopRunner, _ChatTurn
from src.llm.errors import LLMRequestError
from src.trajectories.saver import TrajectoryTurn
from src.turn_state.durability import TurnDurability


def _overflow() -> LLMRequestError:
    return LLMRequestError(
        "Codex stream failed: overflow",
        provider="codex",
        model="gpt-5.6-sol",
        code="context_length_exceeded",
    )


def _history(n: int, size: int) -> list[dict]:
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"h{i}:" + "y" * size}
        for i in range(n)
    ]


_ENVELOPE = [
    {"role": "developer", "content": "preamble"},
    {"role": "user", "content": "CURRENT: do the thing"},
]


def _generation_facts(
    *,
    model: str = "gpt-5.6-terra",
    effort: str | None = "low",
    ladder: list[int] | tuple[int, ...] = (400_000, 280_000),
    rescue_passes: int = 1,
    account_key: str | None = None,
    server_input_tokens: int | None = None,
) -> dict:
    return {
        "provider": "codex",
        "model": model,
        "effort": effort,
        "upstream_provider": None,
        "ladder": list(ladder),
        "budget": {"primary_chars": max(ladder)},
        "attempts": [
            {
                "attempt": attempt,
                "account_key": account_key,
                "server_input_tokens": server_input_tokens,
            }
            for attempt in range(1, rescue_passes + 1)
        ],
    }


class _Gateway:
    """Codex-shaped gateway fake with capture + call_with_tools recording."""

    def __init__(self, script):
        self.client = SimpleNamespace(model="gpt-5.6-sol", reasoning_effort="xhigh")
        # Real gateways expose per-provider clients; resume reconstruction
        # selects the frozen generation's client by these exact names.
        self.codex_client = self.client
        self.ollama_client = None
        self.kimi_client = None
        self.script = script
        self.calls: list[dict] = []
        self.breaker_keys: list[tuple] = []

    def capture_serving_identity(self, config=None):
        from src.discord.llm_gateway import LLMServingIdentity

        return LLMServingIdentity(
            provider="codex",
            client=self.client,
            model=self.client.model,
            reasoning_effort=self.client.reasoning_effort,
        )

    def capacity_breaker_for(self, model=None, provider=None):
        self.breaker_keys.append((model, provider))
        return None

    def recovery_policy(self):
        from src.llm.recovery import RecoveryPolicy

        return RecoveryPolicy(deadline_seconds=30.0)

    def notify_generation_success(self, provider):
        pass

    async def call_with_tools(self, *, messages, system, tools, **kwargs):
        self.calls.append({"messages": list(messages), "kwargs": kwargs})
        return await self.script(len(self.calls), messages)


def _chat_state(messages, *, durability=None) -> _ChatTurn:
    return _ChatTurn(
        policy=CHAT_POLICY,
        chat_cap=3,
        iteration=0,
        stuck_tracker=StuckLoopTracker(),
        wait_judgment_pending=False,
        _cancel=asyncio.Event(),
        _trajectory=TrajectoryTurn(source="discord", channel_id="c1", message_id="r1"),
        trace=None,
        _ch_id="c1",
        _req_id="r1",
        message=SimpleNamespace(
            channel=SimpleNamespace(id=1, typing=lambda: _NullCM()), content="hi"
        ),
        messages=messages,
        tools_used_in_loop=[],
        tools=[],
        system_prompt="sys",
        user_id="u1",
        durability=durability or TurnDurability.disabled(),
        _boundary_request_start=max(0, len(messages) - 2),
        _boundary_elided_replay=0,
        _boundary_envelope_len=min(2, len(messages)),
        _char_latch=None,
        _rescue_passes=0,
        _gen_identity=None,
        # Full persisted census so snapshot_chat_turn works on this stub.
        continuation_count=0,
        max_continuations=2,
        fabrication_retried=False,
        promise_retried=False,
        unavail_retried=False,
        hedging_retried=False,
        code_hedging_retried=False,
        premature_failure_retried=False,
        pending_image_blocks=[],
        _op_tool_details=[],
        _pending_validations=[],
        _validation_required=False,
        _validation_retries=0,
        _max_validation_retries=2,
        _result_store_cap=10,
    )


class _NullCM:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _runner(gateway) -> ToolLoopRunner:
    runner = ToolLoopRunner.__new__(ToolLoopRunner)
    runner._channel_state = ChannelStateRegistry()
    runner._llm_gateway = gateway
    runner._prompt_builder = SimpleNamespace(
        refresh_learned_context=lambda prompt, **kwargs: prompt
    )
    runner._get_config = lambda: SimpleNamespace(openai_codex=None)
    runner._get_context_compressor = lambda: None
    runner._get_compression_stats = lambda: None
    runner.errors_seen = []

    async def _fake_error_done(st, api_err):
        runner.errors_seen.append(api_err)
        return ("terminal", str(api_err))

    runner._llm_error_done = _fake_error_done
    return runner


# ---------------------------------------------------------------------------
# Round-2 reproduction pins (review round 1, blockers 2-5)
# ---------------------------------------------------------------------------


class TestResumeIdentityReconstruction:
    """Blocker 2: a resumed generation is the FROZEN generation — provider,
    client, breaker key, and axes all come from persisted facts."""


    async def test_missing_frozen_provider_ends_honestly(self):
        """The frozen provider's client is gone: the generation ends as an
        honest terminal — zero physical attempts, never a provider switch."""

        async def script(n, messages):
            return SimpleNamespace(text="ok", tool_calls=[], stop_reason="end_turn")

        gw = _Gateway(script)
        gw.codex_client = None
        st = _chat_state(_history(4, 100) + _ENVELOPE)
        st._gen_identity = _generation_facts(
            ladder=[400_000],
            rescue_passes=st._rescue_passes,
        )
        runner = _runner(gw)
        kind, _val = await runner._call_llm(st)
        assert kind == "done"
        assert gw.calls == []
        assert "codex" in str(runner.errors_seen[0])
        # A provider that is no longer configured reads as setup, not config.
        from src.error_presentation import LLM_SETUP_TEXT, user_facing_llm_failure
        from src.llm.errors import LLMNotConfiguredError

        assert isinstance(runner.errors_seen[0], LLMNotConfiguredError)
        assert user_facing_llm_failure(runner.errors_seen[0]) == LLM_SETUP_TEXT


# ---------------------------------------------------------------------------
# Entry-point census (blocker 6): the recovery machinery demonstrated through
# the REAL entry points — full Discord run(), the nondurable web shape,
# run_resumed(), and the native/web loop entry (run_autonomous) — with only
# the wire and collaborators outside the tool loop faked.
# ---------------------------------------------------------------------------


class _RecordingDurability:
    """Durable-chat shape: enabled, admission clear, every hook recorded."""

    def __init__(self, events):
        self.enabled = True
        self.blocked = None
        self._events = events

    def pop_resume_budget(self):
        return None

    async def on_generation_start(self, st, deadline_seconds):
        self._events.append(("gen_start",))

    async def on_context_recovery(self, st):
        self._events.append(("recovery",))

    async def on_guard_injection(self, st):
        self._events.append(("guard",))

    async def settle_terminal(self, *, cancelled, is_error):
        self._events.append(("settle", cancelled, is_error))

    def mark_cancelled(self):
        self._events.append(("cancelled",))


def _census_runner(gw, *, config=None, recorder=None):
    """A REAL ToolLoopRunner over ToolLoopDeps — no phase methods stubbed."""
    from src.discord.tool_loop import ToolLoopDeps

    saved = []

    async def _save(trajectory, **kwargs):
        saved.append((trajectory, kwargs))

    rec = recorder or SimpleNamespace(
        _save_turn_trajectory=_save,
        _maybe_loop_reflect=lambda **kw: None,
        _new_context_trace=lambda: None,
        _record_user_content=lambda trajectory, prompt: None,
    )
    cleared = []

    class RecordingChannelState(ChannelStateRegistry):
        def clear_active_request(self, ch, req, **kwargs):
            cleared.append((ch, req))
            return super().clear_active_request(ch, req, **kwargs)

    async def _set_status(*a, **kw):
        return None

    deps = ToolLoopDeps(
        get_config=lambda: config,
        get_default_system_prompt=lambda: "sys",
        get_context_compressor=lambda: None,
        llm_gateway=gw,
        prompt_builder=SimpleNamespace(
            build_full_prompt=lambda **kw: "sys",
            refresh_learned_context=lambda prompt, **kw: prompt,
        ),
        tool_catalog=SimpleNamespace(merged_definitions=lambda: []),
        channel_state=RecordingChannelState(),
        channel_config=SimpleNamespace(),
        delivery=SimpleNamespace(set_status=_set_status),
        turn_recorder=rec,
        completion_classifier=SimpleNamespace(),
        native_tools=SimpleNamespace(),
        tool_executor=SimpleNamespace(),
        permissions=SimpleNamespace(),
        skill_manager=SimpleNamespace(),
        audit=SimpleNamespace(),
        loop_manager=SimpleNamespace(_loops={}),
        stuck_loop_tracker_cls=StuckLoopTracker,
    )
    runner = ToolLoopRunner(deps)
    return runner, saved, cleared


def _chat_config():
    return SimpleNamespace(
        openai_codex=None,
        tools=SimpleNamespace(
            enabled=True,
            max_tool_iterations_chat=3,
            max_tool_iterations_loop=3,
            tool_timeout_seconds=300,
        ),
        observability=SimpleNamespace(loop_trace=True, max_tool_result_chars=2000),
    )


async def _async_identity(value):
    """Tiny awaitable shim so census setup reads uniformly in async tests."""
    return value


