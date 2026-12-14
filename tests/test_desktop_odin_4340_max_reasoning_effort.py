"""The "max" reasoning effort and its per-model compatibility boundaries.

"max" is served only by the gpt-5.6 family; gpt-5.4 variants
accept it in the API's generic parameter enum but reject it per-model at
request time — the 'minimal' incident class, where a persisted value turns
into a deterministic per-request 400. One shared validator
(``model_rejects_effort`` / ``effort_incompatibility_error``) backs FOUR
enforcement boundaries: config load (pinned here), the admin PUT
(test_web_api_llm_admin), the spawn boundary (test_native_agents_tasks), and
final request construction
(test_openai_codex_client). No boundary clamps; every rejection names the
pair and the efforts the model does accept.
"""
from __future__ import annotations

import pytest

from src.config.schema import (
    CODEX_MODEL_UNSUPPORTED_EFFORTS,
    CODEX_REASONING_EFFORTS,
    allowed_efforts_for_model,
    effort_incompatibility_error,
    model_rejects_effort,
)


class TestSharedValidator:


    @pytest.mark.parametrize(
        "model", ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-astra", "gpt-6.1-sol"]
    )
    def test_recent_models_reject_none_only(self, model):
        # Direct probes: Astra on 2026-09-04, 6.1 Sol on 2026-09-29, both
        # GPT-6.2 models on 2026-11-17, GPT-6.3 Astra on 2026-12-11.
        assert model_rejects_effort(model, "none")
        for e in ("low", "medium", "high", "xhigh", "max"):
            assert not model_rejects_effort(model, e)
        assert allowed_efforts_for_model(model) == CODEX_REASONING_EFFORTS - {"none"}
        msg = effort_incompatibility_error(model, "none")
        assert msg is not None and model in msg and "'none'" in msg and "max" in msg

    def test_gpt_6_1_terra_accepts_every_effort(self):
        # Direct probe 2026-10-26: none..max all serve; no exception entry.
        for e in CODEX_REASONING_EFFORTS:
            assert not model_rejects_effort("gpt-6.1-terra", e)
            assert effort_incompatibility_error("gpt-6.1-terra", e) is None
        assert allowed_efforts_for_model("gpt-6.1-terra") == CODEX_REASONING_EFFORTS


    def test_exception_map_is_exact_known_names(self):
        # Prefix/substring matching would wrongly catch e.g. "gpt-5.4-custom".
        assert not model_rejects_effort("gpt-5.4-custom", "max")
        assert set(CODEX_MODEL_UNSUPPORTED_EFFORTS) == {
            "gpt-5.4", "gpt-5.4-mini", "gpt-6.3-astra", "gpt-6.2-astra", "gpt-6.2-sol",
            "gpt-6-astra", "gpt-6.1-sol",
        }


