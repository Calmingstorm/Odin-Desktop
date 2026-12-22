"""Odin 4.32.0 (PR #823, #799 review) on Desktop: what a config save may treat as unchanged.

A value is skipped as unchanged only when the startup reader already reads it. For a float
setting restated as the same integer, that is decided from the startup reader's own view of the
file on disk; when that view cannot be read, the restatement is written, never assumed unchanged.
"""
import yaml

from src.config import persistence
from src.config.persistence import _loads_as, _patch_config_paths


def test_loads_as_compares_null_and_leaves_other_kinds_to_their_setting():
    assert _loads_as(None, None)
    assert not _loads_as("null", None)
    # Lists and mappings are compared leaf by leaf elsewhere, not as one reading.
    assert _loads_as([1, 2], [1, 2]) and _loads_as({"a": 1}, {"a": 2})


def test_a_float_restatement_is_skipped_only_while_startup_reads_the_file(tmp_path, monkeypatch):
    config = tmp_path / "config.yml"
    original = "learning:\n  loop_reflection_cooldown_hours: 12\n"
    config.write_text(original)
    change = [(("learning", "loop_reflection_cooldown_hours"), 12.0)]
    _patch_config_paths(change, path=config)
    assert config.read_text() == original  # startup already reads 12: nothing to write

    # The file on disk is unreadable to the startup reader (as before a save that requotes it);
    # the written result is read normally afterwards.
    real, calls = persistence._startup_view, []

    def unreadable_once(text, staged_env=None):
        calls.append(text)
        if len(calls) == 1:
            raise yaml.YAMLError("the startup reader cannot read this file")
        return real(text, staged_env)

    monkeypatch.setattr(persistence, "_startup_view", unreadable_once)
    _patch_config_paths(change, path=config)
    assert calls[0] == original
    assert config.read_text() == "learning:\n  loop_reflection_cooldown_hours: 12.0\n"
