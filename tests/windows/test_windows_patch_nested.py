"""Windows 10 and 11: publish inside patch-created directories and undo them on failure."""

from tests.windows.test_windows_patch import apply, patch


async def test_rollback_removes_nested_folders_after_publication(tmp_path):
    (tmp_path / "old.txt").write_bytes(b"original\n")
    locked = tmp_path / "locked.txt"
    locked.write_bytes(b"locked\n")
    with locked.open("rb"):
        (text, code), _ = await apply(tmp_path, patch(
            "*** Add File: new/nested/added.txt", "+added",
            "*** Update File: old.txt", "*** Move to: new/nested/moved.txt", "@@",
            "-original", "+changed",
            "*** Delete File: locked.txt"))
    assert code == 1 and "without changing the final file set" in text, text
    assert "WinError 32" in text and "locked.txt" in text, text
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == {
        "old.txt": b"original\n", "locked.txt": b"locked\n",
    }
