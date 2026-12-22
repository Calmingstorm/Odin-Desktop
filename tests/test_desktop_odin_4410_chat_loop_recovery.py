"""Odin 4.41.0's tests/test_chat_loop_recovery.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from src.discord.channel_state import ChannelStateRegistry
from src.discord.response_guards import StuckLoopTracker
from src.discord.tool_loop import CHAT_POLICY, ToolLoopRunner, _ChatTurn
from src.llm.context_compressor import SurfaceBoundary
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


class TestLoopRescue:
    def _loop_state(self, messages) -> SimpleNamespace:
        boundary = SurfaceBoundary(request_start=2)
        return SimpleNamespace(
            messages=messages,
            system_prompt="sys",
            tools=[],
            _boundary=boundary,
            _char_latch=None,
            context_recoveries=[],
            _iteration_index=0,
        )

    async def test_loop_overflow_rescues_and_latches_on_acceptance(self):
        prev = [
            {"role": "user", "content": "Previous iteration results:\n" + "p" * 400_000},
            {"role": "assistant", "content": "Understood, I have the context."},
        ]
        prompt = [{"role": "user", "content": "GOAL: keep going"}]
        calls = {"n": 0}

        class _Client(SimpleNamespace):
            async def chat_with_tools(self, *, messages, system, tools, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise _overflow()
                return SimpleNamespace(
                    text="ok",
                    tool_calls=[],
                    stop_reason="end_turn",
                    provenance_provider="codex",
                    provenance_model="gpt-5.6-sol",
                    provenance_reasoning_effort="xhigh",
                )

        client = _Client(model="gpt-5.6-sol", reasoning_effort="xhigh")

        class _LoopGateway(_Gateway):
            def __init__(self):
                super().__init__(None)
                self.client = client

        gw = _LoopGateway()
        runner = _runner(gw)
        st = self._loop_state(prev + prompt)
        kind, _val = await runner._call_loop_llm(st)
        assert kind == "ok"
        assert calls["n"] == 2
        assert st._char_latch is not None
        # #826: the first rung's target exceeds this payload, so it would come back
        # unchanged; it is recorded and skipped, and the next rung's shrunk payload
        # is the one resent.
        assert [r["trigger"] for r in st.context_recoveries] == ["overflow", "overflow"]
        assert [r.get("unchanged") for r in st.context_recoveries] == [True, None]
        shrunk = st.context_recoveries[1]
        assert shrunk["compressed_chars"] < shrunk["original_chars"]
        # The current autonomous prompt survived verbatim.
        assert st.messages[-1] == prompt[0]


class TestChatProtectedEnvelopeOverflow:
    async def test_overflow_that_cannot_fit_protected_envelope_fails_honestly(self):
        gw = _Gateway(lambda n, messages: (_ for _ in ()).throw(_overflow()))
        st = _chat_state(
            [
                {"role": "developer", "content": "preamble"},
                {"role": "user", "content": "q" * 500_000},
            ]
        )
        kind, _val = await _runner(gw)._call_llm(st)
        assert kind == "done"
        # #826: the first rung fits the payload unchanged, so the same request is not
        # sent again; the next rung cannot fit the protected envelope and the turn
        # fails honestly after the one rejected call.
        assert len(gw.calls) == 1
        assert st._trajectory.context_recoveries[0]["unchanged"] is True
        assert st._trajectory.context_recoveries[-1]["fits"] is False


class TestSkippedRungCheckpoint:
    """#826 (Odin's review): a skipped, unchanged rung still leaves a checkpoint the
    real codec accepts, with the physical rejection's evidence on the sent rung."""

    async def test_checkpoint_after_a_skipped_rung_is_valid(self):
        from src.turn_state.codec import snapshot_chat_turn, validate_payload

        checkpoints: list[tuple[int, list[dict]]] = []

        class _ValidatingDurability(TurnDurability):
            def __init__(self):
                super().__init__(None, None)

            @property
            def enabled(self):
                return True

            async def on_generation_start(self, st, deadline_seconds):
                return None

            def pop_resume_budget(self):
                return None

            async def on_context_recovery(self, st):
                payload = snapshot_chat_turn(st, store_blob=lambda b: "ref", generation_seq=1)
                validate_payload(payload)  # raises CheckpointInvalidError if inconsistent
                checkpoints.append(
                    (st._rescue_passes, [dict(a) for a in st._gen_identity["attempts"]])
                )

        sent: list[int] = []

        async def script(n, messages):
            sent.append(sum(len(str(m.get("content", ""))) for m in messages))
            if n == 1:
                raise _overflow()
            return SimpleNamespace(text="ok", tool_calls=[], stop_reason="end_turn")

        # About 600K characters: under the first rung, over the second.
        gw = _Gateway(script)
        st = _chat_state(_history(30, 20_000) + _ENVELOPE, durability=_ValidatingDurability())
        kind, _val = await _runner(gw)._call_llm(st)
        assert kind == "ok" and len(gw.calls) == 2
        assert sent[1] < sent[0]  # the resent request was actually smaller
        [(passes, attempts)] = checkpoints
        assert passes == 2
        assert [a["attempt"] for a in attempts] == [1, 2]
        assert attempts[0]["account_key"] is None
        assert attempts[0]["server_input_tokens"] is None
        assert [r.get("unchanged") for r in st._trajectory.context_recoveries] == [True, None]
