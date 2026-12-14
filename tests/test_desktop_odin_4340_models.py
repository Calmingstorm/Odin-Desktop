"""Odin 4.31.0 (PR #797) in Desktop: gpt-6.3-astra leads every Codex model list.

It rejects effort `none` and accepts `low` through `max`, like the GPT-6.2 models, with a
measured usable-input floor of 921,197 tokens. Desktop carries the same engine lines. Odin's new
and changed allowlist cases run here in Desktop form (Desktop's Config has no Discord section and
its served built-ins are the documentation catalogue under the agent-axis policy), next to the
Desktop surfaces Odin does not have: the projected catalogue the app's model pickers read, and
models.main.set. Odin's own floor, seed and hint cases for it run unchanged in
tests/test_desktop_odin_4340_context_budget.py and tests/test_desktop_odin_4340_model_hints.py.

Odin 4.31.0 supersedes two of tests/test_desktop_odin_4300_models.py's cases (the one-order check
and the rendered catalogue with gpt-6.2 first) and changes a third (an allowlist without the
newest models advertises none of them); their 4.31.0 versions run here.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import tests.test_native_agents_tasks as frozen_agents
from src.config.schema import (
    CODEX_REASONING_EFFORTS,
    Config,
    allowed_efforts_for_model,
    effort_incompatibility_error,
    model_rejects_effort,
)
from src.desktop.openrouter_admin import _project_model_catalogue
from src.discord.native_tools.agents_tasks import _spawn_pair_error
from src.tools.agent_tool_policy import (
    agent_allowlist_entries,
    apply_agent_axis_policy,
    effective_agent_model_choices,
)
from src.tools.defs.agents import SPAWN_MODEL_DESCRIPTIONS
from src.tools.model_hints import seed_entry
from src.tools.registry import get_documentation_tool_definitions
from src.web.api import llm_admin
from tests import test_desktop_model_settings as model_settings

service = model_settings.service

NEW = "gpt-6.3-astra"
ORDER = [
    NEW, "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-astra", "gpt-6.1-sol", "gpt-6.1-terra",
    "gpt-6-sol", "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
]


@pytest.fixture(autouse=True)
def isolated_catalogue(monkeypatch):
    monkeypatch.setattr(llm_admin, "_openrouter_cache", {"models": None})


def _raw_catalogue(config):
    return llm_admin._model_catalogue(
        SimpleNamespace(config=config), codex_configured=True, ollama_configured=False,
    )


def _rendered_spawn(agents):
    # Desktop's served built-ins: the documentation catalogue under the agent-axis policy.
    config = Config(openai_codex={"enabled": True}, agents=agents)
    definitions = apply_agent_axis_policy(get_documentation_tool_definitions(), config)
    return next(d for d in definitions if d["name"] == "spawn_agent")


def test_every_codex_model_list_shares_one_order_with_gpt_6_3_astra_first():
    config = Config()
    raw = _raw_catalogue(config)
    assert [row["ref"] for row in raw["codex"]] == ORDER
    assert [row["ref"] for row in _project_model_catalogue(config, raw)["codex"]] == ORDER
    assert [model for model, _description in SPAWN_MODEL_DESCRIPTIONS] == ORDER
    empty = SimpleNamespace(agents=SimpleNamespace(auto_model_allowlist=[]))
    assert agent_allowlist_entries(empty) == ORDER
    # Both agent axes automatic: the spawn tool offers exactly those candidates.
    both_auto = Config(openai_codex={"enabled": True},
                       agents={"model": "auto", "reasoning_effort": "auto"})
    assert effective_agent_model_choices(both_auto) == ORDER
    spawn = _rendered_spawn({"model": "auto", "reasoning_effort": "auto"})
    assert spawn["input_schema"]["properties"]["model"]["enum"] == ORDER


def test_gpt_6_3_astra_rejects_none_and_accepts_low_through_max():
    # Probed 2026-12-11: low..max serve, none is a 400.
    assert model_rejects_effort(NEW, "none")
    assert "none" in (effort_incompatibility_error(NEW, "none") or "")
    for effort in CODEX_REASONING_EFFORTS - {"none"}:
        assert not model_rejects_effort(NEW, effort)
        assert effort_incompatibility_error(NEW, effort) is None
    assert allowed_efforts_for_model(NEW) == CODEX_REASONING_EFFORTS - {"none"}


def test_a_none_pair_for_gpt_6_3_astra_never_loads():
    with pytest.raises(ValueError, match="none"):
        Config(llm_provider={"model": NEW}, openai_codex={"reasoning_effort": "none"})
    assert Config(llm_provider={"model": NEW},
                  openai_codex={"reasoning_effort": "max"}).llm_provider.model == NEW


def test_rendered_auto_catalogue_offers_gpt_6_3_and_6_2_first_with_their_seed_hints():
    spawn = _rendered_spawn({"model": "auto"})
    model = spawn["input_schema"]["properties"]["model"]
    assert model["enum"][:4] == [NEW, "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-astra"]
    for name in (NEW, "gpt-6.2-astra", "gpt-6.2-sol"):
        entry = seed_entry(name)
        assert f"{name} = {entry['property_hint']}" in model["description"]
        assert f"{name} ({entry['clause_hint']})" in spawn["description"]
    # The clause lists them in the same order as the enum.
    description = spawn["description"]
    assert (description.index(f"{NEW} (") < description.index("gpt-6.2-astra (")
            < description.index("gpt-6.2-sol (") < description.index("gpt-6-astra ("))


def test_explicit_allowlist_without_the_newest_models_advertises_none_of_them():
    allowlist = ["gpt-6.1-sol", "gpt-6-luna"]
    spawn = _rendered_spawn({"model": "auto", "auto_model_allowlist": allowlist})
    model = spawn["input_schema"]["properties"]["model"]
    assert model["enum"] == ["gpt-6.1-sol", "gpt-6-luna"]
    for name in (NEW, "gpt-6.2-astra", "gpt-6.2-sol"):
        assert name not in model["description"]
        assert name not in spawn["description"]


def test_explicit_allowlist_of_both_gpt_6_2_models_never_points_at_gpt_6_3_astra():
    # A profile that upgrades with [gpt-6.2-sol, gpt-6.2-astra] keeps its offer, and neither
    # served text sends the parent to a model the same tool refuses.
    allowlist = ["gpt-6.2-sol", "gpt-6.2-astra"]
    spawn = _rendered_spawn({"model": "auto", "auto_model_allowlist": allowlist})
    model = spawn["input_schema"]["properties"]["model"]
    assert model["enum"] == allowlist
    assert NEW not in model["description"]
    assert NEW not in spawn["description"]
    assert "reserve an available Astra for the hardest problems" in model["description"]


def test_explicit_allowlist_with_gpt_6_3_astra_in_gpt_6_2_astras_place_keeps_its_order():
    allowlist = ["gpt-6.2-sol", NEW, "gpt-6-luna"]
    spawn = _rendered_spawn({"model": "auto", "auto_model_allowlist": allowlist})
    model = spawn["input_schema"]["properties"]["model"]
    assert model["enum"] == allowlist
    description = spawn["description"]
    # An explicit allowlist renders "model: text | model: text" in the operator's order.
    assert "Models are listed in the operator's preferred order" in description
    assert (description.index("gpt-6.2-sol: ") < description.index(f"{NEW}: ")
            < description.index("gpt-6-luna: "))
    # The Sol text reserves whichever Astra is offered; none is named for use.
    assert "reserve an available Astra for the hardest problems" in model["description"]
    assert "reserve gpt-" not in model["description"]
    assert "reserve gpt-" not in description


def test_spawn_pair_boundary_refuses_none_for_gpt_6_3_astra():
    cfg = frozen_agents.TestRecentModelSpawnBoundary._cfg
    client = frozen_agents._FakeEffortClient()
    assert "none" in (_spawn_pair_error(cfg(), client, NEW, "none") or "")
    for effort in ("low", "max"):
        assert _spawn_pair_error(cfg(), client, NEW, effort) is None
    # Inherited pair: a fixed gpt-6.3-astra agent model under a "none" main effort is refused.
    client.reasoning_effort = "none"
    assert "none" in (_spawn_pair_error(cfg(agent_model=NEW), client, None, None) or "")


def test_app_picker_row_offers_low_through_max_and_the_shipped_description():
    config = Config()
    rows = {row["ref"]: row for row in _project_model_catalogue(
        config, _raw_catalogue(config))["codex"]}
    efforts = ["low", "medium", "high", "xhigh", "max"]
    row = rows[NEW]
    assert row["efforts"] == efforts
    assert row["effort_capabilities"] == {
        "values": efforts, "source": "core_validation", "restrictions_known": True}
    # Like the GPT-6.2 models: the core refuses none for it.
    assert row["effort_capabilities"] == rows["gpt-6.2-astra"]["effort_capabilities"]
    assert (row["builtin_hint"], row["builtin_hint_source"]) == (
        dict(SPAWN_MODEL_DESCRIPTIONS)[NEW], "catalogue")


@pytest.mark.parametrize("effort", ["low", "max"])
async def test_main_model_saves_gpt_6_3_astra_with_low_and_max(service, effort):
    calls = []

    async def switch(provider, persist, *, model_ref, reasoning_effort):
        calls.append((provider, model_ref, reasoning_effort))
        persist()
        return {"provider": provider, "model": model_ref}

    service.provider.switch_provider = switch
    answer = await service.handle("models.main.set", {
        "model": NEW, "reasoning_effort": effort, "expected_revision": "r0",
    })
    assert calls == [("codex", NEW, effort)]
    assert answer["main_model"] == NEW
    assert service.settings.config.llm_provider.model == NEW
    assert service.settings.config.openai_codex.reasoning_effort == effort
    assert len(service.settings.writes) == 1


async def test_main_model_refuses_gpt_6_3_astra_with_none(service):
    from src.desktop.management import MethodError

    async def switch(*_args, **_kwargs):
        raise AssertionError("an incompatible pair must not reach the provider")

    service.provider.switch_provider = switch
    with pytest.raises(MethodError):
        await service.handle("models.main.set", {
            "model": NEW, "reasoning_effort": "none", "expected_revision": "r0",
        })
    assert service.settings.writes == []
