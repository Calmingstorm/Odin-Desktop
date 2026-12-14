"""Contract battery for the per-model context-budget kernel (campaign phase 1).

Covers the pure resolver (src/llm/context_budget.py), the schema-owned
registry/canonicalizer, and the new configuration fields. The settled
numbers here are the plan-of-record examples — a formula change that moves
any of them is a design change, not a refactor.
"""

from __future__ import annotations

import pytest

from src.config.schema import (
    CODEX_MODEL_INPUT_BUDGETS,
    CODEX_UNKNOWN_MODEL_INPUT_BUDGET,
    input_budget_floor_for_model,
)
from src.llm.context_budget import (
    resolve_context_budget,
)

# ---------------------------------------------------------------------------
# Canonicalizer + registry
# ---------------------------------------------------------------------------


class TestRegistryFloors:
    def test_floors_match_probe_evidence(self):
        # A floor never exceeds its own accepted observation: only sol got
        # the fine-refinement acceptances (921,601); its window-mates proved
        # 917,506 (plan of record R2).
        assert CODEX_MODEL_INPUT_BUDGETS == {
            # GPT-6.3 Astra (Pro usage echo 2026-12-11): accepted 921,197 / rejected
            # at the 921,300 rung.
            "gpt-6.3-astra": 921_197,
            # GPT-6.2 (Pro usage echo 2026-11-17): astra accepted 921,597 /
            # rejected 921,627; sol accepted 921,597 / rejected 921,697.
            "gpt-6.2-astra": 921_597,
            "gpt-6.2-sol": 921_597,
            # astra: probed 2026-09-04 (accepted 917,534 / rejected at 922,000)
            "gpt-6-astra": 917_534,
            # gpt-6.1-sol: Workspace usage echo 2026-09-29 accepted 921,849.
            "gpt-6.1-sol": 921_849,
            # gpt-6.1-terra: Secondary usage echo 2026-10-26 accepted 921,847.
            "gpt-6.1-terra": 921_847,
            # Sol/Luna: accepted usage-echo evidence from 2026-09-22.
            "gpt-6-sol": 921_799,
            "gpt-6-luna": 921_799,
            "gpt-5.6-sol": 921_601,
            "gpt-5.6-terra": 917_506,
            "gpt-5.6-luna": 917_506,
            "gpt-5.4": 917_506,
            "gpt-5.4-mini": 262_146,
        }
        assert CODEX_UNKNOWN_MODEL_INPUT_BUDGET == 272_000


    def test_terra_resolves_to_its_probed_floor_not_the_unknown_default(self):

        assert input_budget_floor_for_model("gpt-6.1-terra") == 921_847
        snap = resolve_context_budget("gpt-6.1-terra")
        assert (snap.canonical_model, snap.base_source) == ("gpt-6.1-terra", "floor")
        assert snap.base_budget == snap.effective_budget == 921_847
        assert snap.primary_chars > resolve_context_budget("gpt-7-unknown").primary_chars

    def test_gpt_6_3_astra_resolves_to_its_probed_floor_not_the_unknown_default(self):

        assert input_budget_floor_for_model("gpt-6.3-astra") == 921_197
        assert input_budget_floor_for_model(" gpt-6.3-astra ") == 921_197
        snap = resolve_context_budget("gpt-6.3-astra")
        assert (snap.canonical_model, snap.base_source) == ("gpt-6.3-astra", "floor")
        assert snap.base_budget == snap.effective_budget == 921_197
        assert snap.primary_chars > resolve_context_budget("gpt-7-unknown").primary_chars

    @pytest.mark.parametrize("model", ["gpt-6.2-astra", "gpt-6.2-sol"])
    def test_gpt_6_2_resolves_to_its_probed_floor_not_the_unknown_default(self, model):

        assert input_budget_floor_for_model(model) == 921_597
        assert input_budget_floor_for_model(f" {model} ") == 921_597
        snap = resolve_context_budget(model)
        assert (snap.canonical_model, snap.base_source) == (model, "floor")
        assert snap.base_budget == snap.effective_budget == 921_597
        assert snap.primary_chars > resolve_context_budget("gpt-7-unknown").primary_chars


# ---------------------------------------------------------------------------
# Resolver characterization — the settled plan-of-record numbers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Overrides, clamps, utilization, ceiling
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Totality — evidence clamps bypass override bounds by design
# ---------------------------------------------------------------------------


class TestCompatibleProfiles:


    def test_compatible_profile_legacy_shape_and_openrouter_catalogue_fallback(self):
        from types import SimpleNamespace

        from src.config.schema import OpenAICompatibleModelProfile
        from src.llm.context_budget import (
            compatible_agent_unavailable_reason,
            compatible_model_profile,
            compatible_usable_input_tokens,
        )

        legacy = OpenAICompatibleModelProfile(
            usable_input_tokens=80000,
            max_output_tokens=20_000,
        )
        assert legacy.total_window_tokens == 100_000
        assert legacy.usable_input_tokens == 80_000
        assert compatible_usable_input_tokens(
            SimpleNamespace(usable_input_tokens="70000")
        ) == 70_000
        assert compatible_usable_input_tokens(
            SimpleNamespace(usable_input_tokens="bad")
        ) is None

        derived = OpenAICompatibleModelProfile(
            total_window_tokens=120_000,
            max_output_tokens=20_000,
        )
        cfg = SimpleNamespace(
            preset="openrouter",
            model_profiles={},
            context_utilization=75,
            openrouter=SimpleNamespace(catalogue_profiles={"vendor/model": derived}),
        )
        assert compatible_model_profile("compat:vendor/model", cfg) is derived
        assert compatible_agent_unavailable_reason("vendor/model", cfg) is None
        assert compatible_agent_unavailable_reason("unknown", cfg) == (
            "no context profile configured"
        )


# ---------------------------------------------------------------------------
# Configuration surface
# ---------------------------------------------------------------------------
