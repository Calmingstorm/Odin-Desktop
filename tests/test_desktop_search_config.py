"""Desktop #184: search folder spellings survive a settings save and a restart."""

import pytest
import yaml

from src.desktop.authority import OwnerAuthority
from src.desktop.paths import ProfilePaths
from src.desktop.provisioning import ensure_profile, provision_fresh_profile
from src.desktop.secrets import ProfileSecretStore
from src.desktop.settings import SettingsService
from tests.test_desktop_settings import MemoryKeyring, save


@pytest.fixture
def paths(tmp_path):
    return ProfilePaths.from_xdg("search-test", home=tmp_path, environ={})


def open_settings(paths, document):
    OwnerAuthority(paths)
    paths.config_file.write_text(document)
    store = ProfileSecretStore(paths, backend=MemoryKeyring())
    return SettingsService(paths, store, config=ensure_profile(paths))


@pytest.mark.parametrize("create", [ensure_profile, provision_fresh_profile])
def test_new_profile_has_only_the_current_search_folder_key(paths, create):
    create(paths)
    document = yaml.safe_load(paths.config_file.read_text())
    assert document["search"] == {"search_db_path": str(paths.data_dir / "search")}
    document["search"]["search_db_path"] = str(paths.data_dir / "custom")
    paths.config_file.write_text(yaml.safe_dump(document))
    assert ensure_profile(paths).search.search_db_path == str(paths.data_dir / "custom")


@pytest.mark.parametrize("folders", [
    {},
    {"search_db_path": "current"},
    {"chromadb_path": "legacy"},
    {"search_db_path": "next", "chromadb_path": "legacy"},
])
async def test_save_and_reset_use_the_existing_search_keys(paths, folders):
    search = {"enabled": False, **folders}
    service = open_settings(paths, yaml.safe_dump({"search": search}) + "# keep this note\n")
    if "chromadb_path" in folders:
        assert service.config.search.search_db_path == "legacy"
    await save(service, "settings.set", [{"path": "search.enabled", "value": True}])
    assert yaml.safe_load(paths.config_file.read_text())["search"] == {**search, "enabled": True}

    result = await save(service, "settings.set", [
        {"path": "search.search_db_path", "value": "next"}])
    assert result["fields"][0]["desired"] == "next"
    expected = dict.fromkeys(folders or ["search_db_path"], "next")
    assert yaml.safe_load(paths.config_file.read_text())["search"] == {"enabled": True, **expected}
    assert ensure_profile(paths).search.search_db_path == "next"

    await save(service, "settings.set", [{"path": "search.search_db_path", "delete": True}])
    assert yaml.safe_load(paths.config_file.read_text())["search"] == {"enabled": True}
    assert "# keep this note" in paths.config_file.read_text()
    assert service.config.search.search_db_path == str(paths.data_dir / "search")
    assert SettingsService(paths, service.secrets).config.search == service.config.search


def test_legacy_search_folder_reference_survives_save_and_restart(paths, monkeypatch):
    monkeypatch.setenv("TEST_SEARCH_DIR", "first")
    service = open_settings(paths, "search:\n  chromadb_path: old # index\n")
    result = service.save_changes([(("search", "search_db_path"), "${TEST_SEARCH_DIR}")])
    assert result["fields"][0]["desired"] == "${TEST_SEARCH_DIR}"
    assert service.config.search.search_db_path == "first"
    text = paths.config_file.read_text()
    assert yaml.safe_load(text)["search"] == {"chromadb_path": "${TEST_SEARCH_DIR}"}
    assert "# index" in text
    monkeypatch.setenv("TEST_SEARCH_DIR", "second #2")
    assert ensure_profile(paths).search.search_db_path == "second #2"


async def test_search_section_save_keeps_the_files_spelling(paths, monkeypatch):
    monkeypatch.setenv("TEST_SEARCH_DIR", "archive")
    service = open_settings(paths, "search: {chromadb_path: old, enabled: true}\n")
    await save(service, "settings.set", [{
        "path": "search", "value": {"enabled": False, "search_db_path": "${TEST_SEARCH_DIR}"},
    }])
    assert yaml.safe_load(paths.config_file.read_text())["search"] == {
        "enabled": False, "chromadb_path": "${TEST_SEARCH_DIR}",
    }
    assert ensure_profile(paths).search == service.config.search


async def test_unchanged_current_folder_in_anchored_section_is_still_accepted(paths):
    document = "search: &index\n  search_db_path: existing\n"
    service = open_settings(paths, document)
    await save(service, "settings.set", [{"path": "search.search_db_path", "value": "existing"}])
    assert paths.config_file.read_text() == document
