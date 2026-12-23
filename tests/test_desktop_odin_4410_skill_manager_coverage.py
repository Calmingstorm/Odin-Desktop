"""Odin 4.41.0's tests/test_skill_manager_coverage.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from unittest.mock import ANY, MagicMock

import pytest

from src.tools.skill_manager import SkillManager


def _skill_code(name="demo", deps=None, description="a demo skill", config_schema=None):
    defn = {
        "name": name,
        "description": description,
        "input_schema": {"type": "object", "properties": {}},
    }
    if deps is not None:
        defn["dependencies"] = deps
    if config_schema is not None:
        defn["config_schema"] = config_schema
    return (
        f"SKILL_DEFINITION = {defn!r}\n\n"
        "async def execute(inp, context):\n"
        "    return 'ok'\n"
    )


@pytest.fixture
def manager(tmp_path):
    return SkillManager(str(tmp_path / "skills"), tool_executor=MagicMock())


class TestSkillManagerLifecycle:
    @pytest.mark.parametrize("mode", [0o600, 0o664, 0o750])
    def test_edit_preserves_file_permissions(self, manager, mode):
        assert "created" in manager.create_skill("demo", _skill_code())
        path = manager.skills_dir / "demo.py"
        path.chmod(mode)
        assert "updated" in manager.edit_skill("demo", _skill_code(description="v2"))
        assert stat.S_IMODE(path.stat().st_mode) == mode

    @pytest.mark.parametrize("denied", [False, True])
    def test_edit_restores_ownership_where_permitted(self, manager, monkeypatch, denied):
        assert "created" in manager.create_skill("demo", _skill_code())
        path = manager.skills_dir / "demo.py"
        path.chmod(0o640)
        # Model a bind mount owned by a different user without requiring root in CI.
        real_stat = Path.stat
        old = path.stat()
        owner = (old.st_uid + 1, old.st_gid + 1)

        def mounted_stat(file, *args, **kwargs):
            info = real_stat(file, *args, **kwargs)
            if file == path and info.st_ino == old.st_ino:
                return os.stat_result((*info[:4], *owner, *info[6:]))
            return info

        chown = MagicMock(side_effect=PermissionError if denied else None)
        monkeypatch.setattr(Path, "stat", mounted_stat)
        monkeypatch.setattr(os, "fchown", chown)
        assert "updated" in manager.edit_skill("demo", _skill_code(description="v2"))
        chown.assert_called_once_with(ANY, *owner)
        assert stat.S_IMODE(path.stat().st_mode) == 0o640

    def test_edit_replaces_symlink_target_atomically_and_delete_only_unlinks(self, tmp_path):
        repo = tmp_path / "repo"
        repo.mkdir()
        target = repo / "source.py"
        target.write_text(_skill_code())
        target.chmod(0o664)
        skills = tmp_path / "skills"
        skills.mkdir()
        link = skills / "demo.py"
        link.symlink_to("../repo/source.py")
        manager = SkillManager(str(skills), MagicMock())
        edited = _skill_code(description="v2")
        with target.open() as previous:
            assert "updated" in manager.edit_skill("demo", edited)
            assert link.is_symlink() and link.resolve() == target
            assert previous.read() == _skill_code()
            assert target.read_text() == edited
        assert stat.S_IMODE(target.stat().st_mode) == 0o664
        assert manager._skills["demo"].file_path == link
        assert "deleted" in manager.delete_skill("demo")
        assert not link.is_symlink() and target.read_text() == edited
