"""Desktop #179 / Odin #924: test_resume_admission's custom endpoint recovery."""

import os

import pytest

from src.discord import turn_resume
from src.llm.errors import LLMCapacityError, LLMRequestError
from src.llm.recovery import RecoveryPolicy
from src.llm.types import LLMResponse
from src.turn_state.store import TurnKey, TurnStatus
from tests.test_desktop_auto_resume import recover_capacity, wait_until
from tests.test_desktop_core_lifecycle import connect, profile, request
from tests.test_desktop_request_core import Provider, configured, service, settled


@pytest.mark.parametrize("automatic", [False, True], ids=["resume", "automatic"])
@pytest.mark.parametrize("dialect,setting,sent", [
    ("none", "medium", None),
    ("openai_reasoning_effort", "medium", "medium"),
    ("thinking_type", "medium", "adaptive"),
    ("openrouter_reasoning", "high", "high"),
])
async def test_resume_shortened_generation(
    tmp_path, monkeypatch, dialect, setting, sent, automatic,
):
    monkeypatch.setattr(turn_resume, "_AUTO_POLL_SECONDS", 0.01)
    paths, socket_path, token_file = profile(tmp_path)
    provider = Provider()
    provider.model = "deepseek-v4-flash"
    core = service(paths, socket_path, token_file, provider)

    def config(paths):
        cfg = configured(paths)
        cfg.turn_state.auto_resume = automatic
        cfg.llm_provider.model = f"compat:{provider.model}"
        endpoint = cfg.openai_compatible
        endpoint.model = provider.model
        endpoint.reasoning_dialect, endpoint.reasoning_effort = dialect, setting
        return cfg

    async def history(*args, **kwargs):
        # Supply just the long history; shortening, journaling, suspension and
        # both Desktop admission paths run through the real engine.
        return [{"role": ("user", "assistant")[i % 2], "content": f"{i} " + "y" * 10_000}
                for i in range(60)] + [{"role": "user", "content": "Finish this request"}]

    available = False
    attempts = []

    async def respond(**kwargs):
        attempts.append(kwargs)
        if len(attempts) == 1:
            raise LLMRequestError("too long", provider="compat", model=provider.model,
                                  code="context_length_exceeded")
        if not available:
            raise LLMCapacityError("temporary", provider="compat", model=provider.model)
        return LLMResponse(text="Finished the original request.")

    core.config_provider = config
    provider.chat_with_tools = respond
    read_fd, write_fd = os.pipe()
    writer = None
    try:
        await core.start(read_fd)
        deps = core.engine.deps
        monkeypatch.setattr(deps.sessions, "get_task_history", history)
        deps.llm_gateway._recovery_policy_source = lambda: RecoveryPolicy(
            deadline_seconds=0.6, backoff_base=0.05, backoff_cap=0.1, retry_after_cap=0.1)
        reader, writer, _ = await connect(socket_path)
        created = await request(reader, writer, "conversations.create", {})
        cid = created["result"]["conversation"]["id"]
        result = await request(reader, writer, "submission.send", {
            "client_submission_id": "long", "conversation_id": cid, "text": "Finish this request"})
        rid = result["result"]["request_id"]
        await settled(core)
        assert core.requests.get_request(rid)["state"] == "suspended"
        key = TurnKey("conversation", cid, rid)
        fields = deps.turn_store.load_resumable_sync(key)["payload"]["fields"]
        identity = fields["_gen_identity"]
        assert fields["_rescue_passes"] > 0
        assert (identity["provider"], identity["effort"]) == ("compat", sent)
        assert len(attempts) > 1 and attempts[0]["messages"] != attempts[1]["messages"]

        # A changed preference must not replace the saved generation's effort.
        core.config.openai_compatible.reasoning_effort = "low"
        before = len(attempts)
        available = True
        recover_capacity(core)
        if automatic:
            await wait_until(lambda: core.requests.get_request(rid)["state"] == "completed")
        else:
            resumed = await request(reader, writer, "control.resume", {
                "control_command_id": "explicit", "conversation_id": cid,
                "request_id": rid, "generation": 1})
            assert resumed["result"] == {"disposition": "admitted"}
        await settled(core)
        assert deps.turn_store.turn_status_sync(key) == TurnStatus.TERMINAL_COMPLETED
        [call] = attempts[before:]
        assert call["messages"] == fields["messages"]
        assert call.get("reasoning_effort") == sent
        snapshot = await request(reader, writer, "conversation.snapshot", {"conversation_id": cid})
        final = snapshot["result"]["messages"]["items"][-1]
        assert final["text"] == "Finished the original request."
    finally:
        if writer is not None:
            writer.close()
            await writer.wait_closed()
        await core.close()
        os.close(read_fd)
        os.close(write_fd)
