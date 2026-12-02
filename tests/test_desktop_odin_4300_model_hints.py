

from src.tools import get_tool_definitions
from src.tools.agent_tool_policy import apply_agent_axis_policy
from src.tools.model_hints import MODEL_HINT_CATALOGUE, seed_entry


def _spawn(config, rollup=None):
    defs = apply_agent_axis_policy(get_tool_definitions(), config, usage_rollup=rollup)
    return next(tool for tool in defs if tool["name"] == "spawn_agent")


def test_catalogue_integrity_preserves_authored_and_derived_hint_inventory():
    """The checked-in catalogue is deliberately a finite, auditable snapshot."""
    assert len(MODEL_HINT_CATALOGUE) == 144
    assert sum("hint" in entry for entry in MODEL_HINT_CATALOGUE.values()) == 134
    assert sum("hint_derived" in entry for entry in MODEL_HINT_CATALOGUE.values()) == 118
    # 16 authored provider hints plus the ten shipped Codex tier entries.
    assert sum("hint_derived" not in entry for entry in MODEL_HINT_CATALOGUE.values()) == 26


def test_seed_generator_dates_new_codex_entries_without_a_previous_seed():
    import ast
    from pathlib import Path

    source = Path("scripts/generate_model_hints_seed.py").read_text()
    node = next(n for n in ast.parse(source).body
                if isinstance(n, ast.FunctionDef) and n.name == "entry_as_of")
    namespace = {"AS_OF": "2026-09-22", "_previous_models": {}}
    exec(compile(ast.Module(body=[node], type_ignores=[]), "entry_as_of", "exec"), namespace)
    entry_as_of = namespace["entry_as_of"]
    assert entry_as_of("codex/gpt-6.2-astra") == "2026-11-17"
    assert entry_as_of("codex/gpt-6.2-sol") == "2026-11-17"
    assert entry_as_of("codex/gpt-6.1-terra") == "2026-10-26"
    assert entry_as_of("codex/gpt-6.1-sol") == "2026-09-29"
    assert entry_as_of("codex/gpt-6-sol") == "2026-09-22"
    namespace["_previous_models"] = {"codex/gpt-6.1-terra": {"as_of": "2026-11-01"}}
    assert entry_as_of("codex/gpt-6.1-terra") == "2026-11-01"


def test_gpt_6_1_terra_seed_matches_spawn_copy_between_the_two_sols():
    from src.tools.defs.agents import SPAWN_MODEL_DESCRIPTIONS

    models = [name for name, _description in SPAWN_MODEL_DESCRIPTIONS]
    assert models.index("gpt-6.1-terra") == models.index("gpt-6.1-sol") + 1
    assert models.index("gpt-6-sol") == models.index("gpt-6.1-terra") + 1
    description = dict(SPAWN_MODEL_DESCRIPTIONS)["gpt-6.1-terra"]
    assert "slightly less capable than gpt-6.1-sol but cheaper" in description
    assert "escalating to gpt-6.1-sol for harder problems" in description
    # It serves effort "none", so it must not inherit 6.1 Sol's warning.
    assert "rejects effort" not in description
    entry = seed_entry("gpt-6.1-terra")
    assert entry["clause_hint"] == description
    assert entry["property_hint"] == description
    assert (entry["as_of"], entry["structural_source"]) == ("2026-10-26", "shipped")


def test_gpt_6_2_seed_matches_spawn_copy_astra_first_then_sol():
    from src.tools.defs.agents import SPAWN_MODEL_DESCRIPTIONS

    models = [name for name, _description in SPAWN_MODEL_DESCRIPTIONS]
    assert models[:3] == ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-astra"]
    descriptions = dict(SPAWN_MODEL_DESCRIPTIONS)
    assert "ahead of gpt-6-astra" in descriptions["gpt-6.2-astra"]
    assert "ahead of gpt-6.1-sol" in descriptions["gpt-6.2-sol"]
    assert "reserve gpt-6.2-astra for the hardest problems" in descriptions["gpt-6.2-sol"]
    # Ranking is the operator's preference, not a measured capability claim.
    assert "deepest reasoning" not in descriptions["gpt-6.2-astra"]
    for model in ("gpt-6.2-astra", "gpt-6.2-sol"):
        description = descriptions[model]
        # Probed 2026-11-17: both reject effort "none", so both carry the warning.
        assert description.endswith("rejects effort 'none'")
        entry = seed_entry(model)
        assert entry["clause_hint"] == description
        assert entry["property_hint"] == description
        assert (entry["as_of"], entry["structural_source"]) == ("2026-11-17", "shipped")


