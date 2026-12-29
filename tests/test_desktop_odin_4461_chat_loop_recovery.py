"""Endpoint-specific effort names in saved generation evidence (#924)."""
import pytest

from src.turn_state.codec import CheckpointInvalidError, snapshot_chat_turn, validate_payload
from tests.test_chat_loop_recovery import _chat_state, _generation_facts


@pytest.mark.parametrize("provider", ["compat", "kimi"])
def test_endpoint_effort_in_recovery_fields(provider):
    state = _chat_state([{"role": "user", "content": "hi"}])
    payload = snapshot_chat_turn(state, store_blob=lambda b: "ref", generation_seq=1)

    def endpoint_effort(effort):
        identity = {**_generation_facts(), "provider": provider, "model": "deepseek-chat",
                    "effort": effort}
        return {**payload, "fields": {**payload["fields"], "_rescue_passes": 1,
                                      "_gen_identity": identity}}

    for effort in ("medium", "none", "adaptive", "a-word-of-its-own"):
        validate_payload(endpoint_effort(effort))
    for effort in ("", "  ", 5, ["high"], "x" * 65):
        with pytest.raises(CheckpointInvalidError, match="null or a short name"):
            validate_payload(endpoint_effort(effort))
