"""Odin 4.41.0's tests/test_skill_definition_publication.py:
the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's skill modules carry a per-directory prefix, so their name is asked of the manager.
"""

import pickle
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.tools.skill_manager import SkillManager


def source(name="example", **changes):
    definition = {
        "name": name,
        "description": "A healthy tool",
        "input_schema": {"type": "object", "properties": {}},
    }
    definition.update(changes)
    return f"SKILL_DEFINITION = {definition!r}\nasync def execute(inp, context): return 'ok'\n"


@pytest.mark.parametrize("mode", ["create", "edit", "repair"])
def test_failed_publication_preserves_file_module_and_diagnostics(tmp_path, monkeypatch, mode):
    path = tmp_path / "publish.py"
    if mode != "create":
        path.write_text(source("publish") if mode == "edit" else "bad syntax")
    manager = SkillManager(str(tmp_path), MagicMock())
    before = {p: p.read_bytes() for p in tmp_path.glob("*.py")}
    errors = manager.definition_errors.copy()
    old = manager._skills.get("publish")
    module_name = manager._module_prefix + "publish"
    module = sys.modules.get(module_name)
    files = set(tmp_path.iterdir())
    candidate = source("publish", description="new")

    def denied(temp, destination):
        assert Path(temp).parent == tmp_path and destination == path
        assert Path(temp).read_text() == candidate
        assert {p: p.read_bytes() for p in tmp_path.glob("*.py")} == before
        assert sys.modules.get(module_name) is module
        raise PermissionError("not writable")

    monkeypatch.setattr("src.tools.skill_manager.os.replace", denied)
    save = manager.edit_skill if old else manager.create_skill
    assert "Failed to write skill file: not writable" in save("publish", candidate)
    assert set(tmp_path.iterdir()) == files
    assert {p: p.read_bytes() for p in tmp_path.glob("*.py")} == before
    assert manager._skills.get("publish") is old
    assert manager.definition_errors == errors
    assert sys.modules.get(module_name) is module


async def test_candidate_runs_with_its_final_path_and_module_name(tmp_path):
    manager = SkillManager(str(tmp_path), MagicMock(check_permission=lambda *_: None))
    assert "created" in manager.create_skill("paths", source("paths") + "version = 'old'")
    name = manager._skills["paths"].module_name
    original = sys.modules[name]
    assert original.__name__ == name and name.endswith("_paths")
    path = tmp_path / "paths.py"
    candidate = source("paths") + f"""
import sys
from dataclasses import dataclass
assert __file__ == {str(path)!r}
assert __name__ == __spec__.name == {name!r}
version = 'new'
assert sys.modules[__name__].version == version
@dataclass
class Row:
    value: str
async def execute(inp, context):
    return Row(version).value
"""
    assert "Reverted" in manager.edit_skill("paths", candidate + "raise RuntimeError()")
    assert sys.modules[name] is original
    assert "updated" in manager.edit_skill("paths", candidate)
    assert sys.modules[name].version == "new"
    assert path.read_text() == candidate
    assert await manager.execute("paths", {}) == "new"
    manager.delete_skill("paths")
    assert name not in sys.modules


def test_class_pickled_after_edit_loads_after_restart_by_file_stem(tmp_path):
    (tmp_path / "custom.py").write_text(source("records"))
    manager = SkillManager(str(tmp_path), MagicMock())
    assert "updated" in manager.edit_skill("records", source("records") + "class Row: pass")
    name = manager._skills["records"].module_name
    data = pickle.dumps(sys.modules[name].Row())
    manager._unload_skill("records")

    restarted = SkillManager(str(tmp_path), MagicMock())
    assert isinstance(pickle.loads(data), sys.modules[name].Row)
    restarted.delete_skill("records")
