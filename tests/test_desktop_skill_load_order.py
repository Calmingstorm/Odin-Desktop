"""Desktop loads existing and edited skills like ordinary Python modules."""
import asyncio
import sys
import threading

import pytest

from src.desktop.management import MethodError
from tests.test_desktop_odin_4410_skills_owner import signed_in
from tests.test_desktop_skills import code
from tests.test_desktop_skills import graph as graph


async def test_config_before_import(graph, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("SKILL_TEST_REGION", "default")
    (tmp_path / "skill_region_client.py").write_text(
        "import os\nREGION = os.getenv('SKILL_TEST_REGION')\n")
    source = ("import os\nos.environ['SKILL_TEST_REGION'] = 'eu'\n"
              "from skill_region_client import REGION\n" + code(body="return REGION"))
    try:
        with signed_in(graph) as service:
            await service.start()
            await service.handle("skills.save", {"name": "demo", "code": source})
            result = await service.handle("skills.test", {"name": "demo"})
            assert result == {"result": "eu", "is_error": False}
    finally:
        sys.modules.pop("skill_region_client", None)


async def test_failed_import_only_once(graph, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(tmp_path))
    seen = tmp_path / "calls.txt"
    (tmp_path / "skill_stats_client.py").write_text(
        f"with open({str(seen)!r}, 'a') as f: f.write('init\\n')\n"
        "import missing_skill_stats_package\n")
    with signed_in(graph) as service:
        await service.start()
        with pytest.raises(MethodError):
            await service.handle("skills.save", {
                "name": "demo", "code": "import skill_stats_client\n" + code()})
        assert seen.read_text().splitlines() == ["init"]


async def test_existing_skill_uses_asyncio_run(graph):
    source = ("import asyncio\nasync def load_catalog():\n    await asyncio.sleep(0)\n"
              "    return {'north': 'blue'}\n"
              "catalog = asyncio.run(load_catalog())\n" + code(body="return catalog['north']"))
    folder = graph.settings.paths.data_dir / "skills"
    folder.mkdir()
    path = folder / "demo.py"
    path.write_text(source)
    with signed_in(graph) as service:
        await service.start()
        assert path.read_text() == source
        assert service.skill_manager.has_skill("demo"), service.skill_manager.definition_errors
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "blue", "is_error": False}


async def test_slow_module_body_runs_once_off_loop(graph, tmp_path):
    # Importing sqlite3, even with a connect call in execute, is not opening a
    # connection at load time. A second initialization would repeat the write.
    seen = tmp_path / "loads.txt"
    source = ("import sqlite3, threading, time\n"
              f"with open({str(seen)!r}, 'a') as f: print(threading.get_ident(), file=f)\n"
              "time.sleep(.35)\n" + code(body="sqlite3.connect(':memory:').close(); return 'ok'"))
    with signed_in(graph) as service:
        await service.start()
        loop = asyncio.get_running_loop()
        ticks = [loop.time()]
        save = asyncio.create_task(service.handle("skills.save", {"name": "demo", "code": source}))
        while not save.done():
            await asyncio.sleep(.01)
            ticks.append(loop.time())
        await save
        assert max(b - a for a, b in zip(ticks, ticks[1:], strict=False)) < .25
        [worker] = seen.read_text().splitlines()
        assert int(worker) != threading.get_ident()
        assert await service.handle("skills.test", {"name": "demo"}) == {
            "result": "ok", "is_error": False}
