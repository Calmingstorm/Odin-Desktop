"""Source boundaries and the last check before a settings file is replaced."""

import pytest

from src.config.collection_text import CollectionText
from src.config.persistence import (
    DELETE_CONFIG_PATH,
    ConfigPersistError,
    _dump_atomic,
    _load_document,
    _retain_list_items,
    patch_config_paths,
)
from src.config.webhook_text import WebhookTextPatch


def test_duplicate_from_renderer_aborts_save_instead_of_retrying(tmp_path, monkeypatch):
    path = tmp_path / "config.yml"
    original = b"section:\n  first: 1\n  next: 2\n"
    path.write_bytes(original)
    before = path.stat()
    with monkeypatch.context() as patch:
        patch.setattr(CollectionText, "result", lambda self: (
            "section:\n  first: 1\n  next: private-value\n  next: 3\n"
        ))
        with pytest.raises(ConfigPersistError, match="^config file unreadable or malformed$"):
            patch_config_paths([(("section",), {"first": 1, "next": 3})], path=path)
    assert path.read_bytes() == original and path.stat().st_ino == before.st_ino
    patch_config_paths([(("section", "next"), 4)], path=path)
    assert _load_document(path)[0] == {"section": {"first": 1, "next": 4}}


@pytest.mark.parametrize("guarded", [False, True])
def test_atomic_writer_rejects_repeated_keys_even_with_bare_bindings(tmp_path, guarded):
    path = tmp_path / "config.yml"
    text = "section: [${ITEM:-foo}]\nkept: 1\n"
    path.write_text(text)
    guard = (text, [], []) if guarded else None
    with pytest.raises(ConfigPersistError, match="^config file unreadable or malformed$"):
        _dump_atomic(None, path, 0o600, raw_text=text + "kept: 1\n", guard=guard)
    assert path.read_text() == text


@pytest.mark.parametrize("second", [1, 2])
def test_preexisting_duplicates_are_not_silently_repaired(tmp_path, second):
    path = tmp_path / "config.yml"
    text = f"section:\n  key: 1\n  key: {second}\n"
    path.write_text(text)
    with pytest.raises(ConfigPersistError, match="unreadable or malformed"):
        patch_config_paths([(("other",), 3)], path=path)
    assert path.read_text() == text


def test_flow_empty_value_before_spaced_separator_and_note(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("section: {empty: , # keep, too\n  next: 1}\n")
    wanted = {"empty": None, "next": 2}
    patch_config_paths([(("section",), wanted)], path=path)
    assert _load_document(path)[0] == {"section": wanted}
    assert path.read_text().count("# keep, too") == 1


def test_fill_delete_and_append_by_path_around_empty_entries(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("section:\n  first  : # keep\n  remove:\n  last:\n# trailer\nother: 2\n")
    patch_config_paths([(("section", "first"), "set"),
                        (("section", "remove"), DELETE_CONFIG_PATH),
                        (("section", "added"), [3])], path=path)
    assert _load_document(path)[0] == {
        "section": {"first": "set", "last": None, "added": [3]}, "other": 2,
    }
    assert "first  : set # keep\n  last:\n  added:" in path.read_text()
    assert path.read_text().endswith("# trailer\nother: 2\n")


def test_flow_splice_keeps_unbound_and_escaped_items_literal():
    from ruamel.yaml.comments import CommentedSeq

    bindings = {"escaped": r"\x24", "splice": "${DISABLED}"}
    submitted = ["read_file", r"\x24", "run_command", "run_script"]
    rendered, expected = _retain_list_items(
        CommentedSeq(["read_file", "escaped", "splice"]), submitted, bindings,
        {"DISABLED": "run_command, run_script"}, tools=True,
    )
    assert rendered == ["read_file", r"\x24", "splice"]
    assert expected == submitted


def test_event_edit_does_not_consume_empty_item_or_next_field():
    text = ("outbound_webhooks:\r\n  targets:\r\n  - id: one\r\n    events:\r\n"
            "    - # optional\r\n    - health\r\n    name: kept\r\n")
    patch = WebhookTextPatch(text)
    patch.update(0, {"events": ["health", "alert"]}, old_events=[None, "health"])
    assert patch.text == text.replace("- # optional", " # optional").replace(
        "- health\r\n", "- health\r\n    - alert\r\n")


def test_event_fallback_indents_replacement_below_key(monkeypatch):
    def unsupported_layout(*args):
        raise ValueError("cannot preserve event layout")

    monkeypatch.setattr(CollectionText, "replace_events", unsupported_layout)
    text = ("outbound_webhooks:\n  targets:\n  - id: one\n    events: # keep\n"
            "    - health\n    name: kept\n")
    patch = WebhookTextPatch(text)
    patch.update(0, {"events": ["alert"]}, old_events=["health"])
    assert patch.text == text.replace("    - health", "      [alert]")
    patch.validate({"outbound_webhooks": {"targets": [
        {"id": "one", "events": ["alert"], "name": "kept"},
    ]}})
