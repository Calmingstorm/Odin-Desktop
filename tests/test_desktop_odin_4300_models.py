"""Odin 4.30.0 (PR #776) in Desktop: gpt-6.2-astra and gpt-6.2-sol lead every Codex model list.

Both reject effort `none` and accept `low` through `max`, with measured usable-input floors
of 921,597 tokens. Desktop carries the same engine lines. Odin's new cases run here in Desktop
form (Desktop's Config has no Discord section and its served built-ins are the documentation
catalogue under the agent-axis policy), next to the Desktop surfaces Odin does not have: the
projected catalogue the app's model pickers read, and models.main.set.

Odin 4.30.0 also supersedes four of tests/test_desktop_odin_4250_cases.py's list cases; Odin
4.31.0 (PR #797, Desktop 1.11.0) puts gpt-6.3-astra first, which supersedes this file's one-order
and rendered-catalogue cases and changes its allowlist case. Their 4.31.0 versions run in
tests/test_desktop_odin_4340_models.py; Odin's own floor and hint-catalogue cases run in
tests/test_desktop_odin_4340_context_budget.py and tests/test_desktop_odin_4340_model_hints.py,
and his legacy-defaults case in tests/test_desktop_odin_4340_agent_tool_policy_branch_coverage.py.
"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

import tests.test_native_agents_tasks as frozen_agents
from src.config.schema import (
    CODEX_MODEL_INPUT_BUDGETS,
    CODEX_REASONING_EFFORTS,
    Config,
    allowed_efforts_for_model,
    effort_incompatibility_error,
    input_budget_floor_for_model,
    model_rejects_effort,
)
from src.desktop.openrouter_admin import _project_model_catalogue
from src.discord.native_tools.agents_tasks import _spawn_pair_error
from src.llm.context_budget import resolve_context_budget
from src.tools.defs.agents import SPAWN_MODEL_DESCRIPTIONS
from src.tools.model_hints import seed_entry
from src.web.api import llm_admin
from tests import test_desktop_model_settings as model_settings

service = model_settings.service

ASTRA, SOL = "gpt-6.2-astra", "gpt-6.2-sol"
NEW = (ASTRA, SOL)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolated_catalogue(monkeypatch):
    monkeypatch.setattr(llm_admin, "_openrouter_cache", {"models": None})


def _raw_catalogue(config):
    return llm_admin._model_catalogue(
        SimpleNamespace(config=config), codex_configured=True, ollama_configured=False,
    )


@pytest.mark.parametrize("model", NEW)
def test_gpt_6_2_rejects_none_and_accepts_low_through_max(model):
    # Probed 2026-11-17 on the Pro account: low..max serve, none is a 400.
    assert model_rejects_effort(model, "none")
    assert "none" in (effort_incompatibility_error(model, "none") or "")
    for effort in CODEX_REASONING_EFFORTS - {"none"}:
        assert not model_rejects_effort(model, effort)
        assert effort_incompatibility_error(model, effort) is None
    assert allowed_efforts_for_model(model) == CODEX_REASONING_EFFORTS - {"none"}


@pytest.mark.parametrize("model", NEW)
def test_gpt_6_2_resolves_to_its_probed_floor_not_the_unknown_default(model):
    assert CODEX_MODEL_INPUT_BUDGETS[model] == 921_597
    assert input_budget_floor_for_model(model) == 921_597
    snap = resolve_context_budget(model)
    assert (snap.canonical_model, snap.base_source) == (model, "floor")
    assert snap.base_budget == snap.effective_budget == 921_597
    assert snap.primary_chars > resolve_context_budget("gpt-7-unknown").primary_chars


@pytest.mark.parametrize("model", NEW)
def test_a_none_pair_for_gpt_6_2_never_loads(model):
    with pytest.raises(ValueError, match="none"):
        Config(llm_provider={"model": model}, openai_codex={"reasoning_effort": "none"})
    assert Config(llm_provider={"model": model},
                  openai_codex={"reasoning_effort": "max"}).llm_provider.model == model


@pytest.mark.parametrize("model", NEW)
def test_gpt_6_2_seed_matches_its_spawn_copy(model):
    description = dict(SPAWN_MODEL_DESCRIPTIONS)[model]
    entry = seed_entry(model)
    assert entry["clause_hint"] == description
    assert entry["property_hint"] == description
    assert (entry["as_of"], entry["structural_source"]) == ("2026-11-17", "shipped")


def test_seed_generator_dates_gpt_6_2_entries_without_a_previous_seed():
    source = (ROOT / "scripts/generate_model_hints_seed.py").read_text()
    node = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "entry_as_of")
    namespace = {"AS_OF": "2026-09-22", "_previous_models": {}}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "entry_as_of", "exec"), namespace)
    entry_as_of = namespace["entry_as_of"]
    assert entry_as_of("codex/gpt-6.2-astra") == "2026-11-17"
    assert entry_as_of("codex/gpt-6.2-sol") == "2026-11-17"
    assert entry_as_of("codex/gpt-6.1-terra") == "2026-10-26"


@pytest.mark.parametrize("model", NEW)
def test_spawn_pair_boundary_refuses_none_for_gpt_6_2(model):
    cfg = frozen_agents.TestRecentModelSpawnBoundary._cfg
    client = frozen_agents._FakeEffortClient()
    assert "none" in (_spawn_pair_error(cfg(), client, model, "none") or "")
    for effort in ("low", "max"):
        assert _spawn_pair_error(cfg(), client, model, effort) is None
    # Inherited pair: a fixed gpt-6.2 agent model under a "none" main effort is refused.
    client.reasoning_effort = "none"
    assert "none" in (_spawn_pair_error(cfg(agent_model=model), client, None, None) or "")


def test_app_picker_rows_offer_low_through_max_and_the_shipped_descriptions():
    config = Config()
    rows = {row["ref"]: row for row in _project_model_catalogue(
        config, _raw_catalogue(config))["codex"]}
    efforts = ["low", "medium", "high", "xhigh", "max"]
    for name in NEW:
        row = rows[name]
        assert row["efforts"] == efforts
        assert row["effort_capabilities"] == {
            "values": efforts, "source": "core_validation", "restrictions_known": True}
        # Like gpt-6.1-sol: the core refuses none for it.
        assert row["effort_capabilities"] == rows["gpt-6.1-sol"]["effort_capabilities"]
        assert (row["builtin_hint"], row["builtin_hint_source"]) == (
            dict(SPAWN_MODEL_DESCRIPTIONS)[name], "catalogue")


@pytest.mark.parametrize("model,effort", [(ASTRA, "low"), (ASTRA, "max"), (SOL, "low"),
                                          (SOL, "max")])
async def test_main_model_saves_gpt_6_2_with_low_and_max(service, model, effort):
    calls = []

    async def switch(provider, persist, *, model_ref, reasoning_effort):
        calls.append((provider, model_ref, reasoning_effort))
        persist()
        return {"provider": provider, "model": model_ref}

    service.provider.switch_provider = switch
    answer = await service.handle("models.main.set", {
        "model": model, "reasoning_effort": effort, "expected_revision": "r0",
    })
    assert calls == [("codex", model, effort)]
    assert answer["main_model"] == model
    assert service.settings.config.llm_provider.model == model
    assert service.settings.config.openai_codex.reasoning_effort == effort
    assert len(service.settings.writes) == 1


@pytest.mark.parametrize("model", NEW)
async def test_main_model_refuses_gpt_6_2_with_none(service, model):
    from src.desktop.management import MethodError

    async def switch(*_args, **_kwargs):
        raise AssertionError("an incompatible pair must not reach the provider")

    service.provider.switch_provider = switch
    with pytest.raises(MethodError):
        await service.handle("models.main.set", {
            "model": model, "reasoning_effort": "none", "expected_revision": "r0",
        })
    assert service.settings.writes == []
