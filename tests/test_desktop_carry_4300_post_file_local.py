"""Odin 4.29.0's bounded local post_file read (#760) on Desktop's real engine.

post_file of a local file used to read the whole file on the event loop. It now
reads at most the 25 MB limit plus one byte in a worker thread, behind the host
lease, refuses named pipes and devices, and an oversize refusal gives the real
size. These run the real Desktop engine: executor, the copied media handler
through DesktopMediaTools, durable delivery and the artifact store.
"""

import os
from pathlib import Path

import pytest

from src.config.schema import ToolHost
from src.discord.native_tools import media
from tests.test_desktop_post_file_retained import artifact_bytes, posted, run_tool
from tests.test_desktop_post_file_retained import d17_graph as retained_graph

d17_graph = retained_graph  # the real engine: executor, delivery and the artifact store

LIMIT = 25 * 1024 * 1024


def local_file(graph, name, data=b""):
    engine, requests, provider, transcript, artifacts, cid, cfg = graph
    engine.deps.tool_executor.host_registry.publish({"localhost": ToolHost(address="localhost")})
    path = Path(cfg.tools.local_working_dir) / name
    path.write_bytes(data)
    return path


async def test_a_small_local_file_still_posts_whole(d17_graph, monkeypatch):
    workers = []
    real = media.to_thread_settled

    async def recording(func, *args, **kwargs):
        workers.append(func.__name__)
        return await real(func, *args, **kwargs)

    monkeypatch.setattr(media, "to_thread_settled", recording)
    path = local_file(d17_graph, "report.txt", b"the report\n" * 100)
    seen = await run_tool(d17_graph, "post_file", {"host": "localhost", "path": str(path)})
    assert seen == "Posted `report.txt` (1.1 KB) to conversation."
    [(_, artifact)] = posted(d17_graph)
    assert artifact_bytes(d17_graph, artifact) == b"the report\n" * 100
    # Read off the event loop, in a worker thread.
    assert workers == ["_read_local_file"]


async def test_an_oversized_file_reads_only_the_limit_and_reports_its_size(d17_graph,
                                                                          monkeypatch):
    path = local_file(d17_graph, "big.bin")
    with open(path, "r+b") as handle:
        handle.truncate(30 * 1024 * 1024)  # sparse: 30 MB on paper, nothing on disk
    reads = []
    real = media._read_local_file

    def spy(file_path, limit):
        data, size = real(file_path, limit)
        reads.append((len(data), size, limit))
        return data, size

    monkeypatch.setattr(media, "_read_local_file", spy)
    seen = await run_tool(d17_graph, "post_file", {"host": "localhost", "path": str(path)})
    assert seen.startswith("Error (tool reported failure):"), seen
    assert "File too large to post (30.0 MB). Conversation attachment limit is 25 MB." in seen
    assert reads == [(LIMIT + 1, 30 * 1024 * 1024, LIMIT)]
    assert posted(d17_graph) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes are a POSIX feature")
async def test_a_named_pipe_is_refused_without_blocking(d17_graph):
    engine, requests, provider, transcript, artifacts, cid, cfg = d17_graph
    local_file(d17_graph, "placeholder")
    pipe = Path(cfg.tools.local_working_dir) / "pipe"
    os.mkfifo(pipe)
    seen = await run_tool(d17_graph, "post_file", {"host": "localhost", "path": str(pipe)})
    assert seen.startswith("Failed to read file:") and "Not a regular file" in seen, seen
    assert posted(d17_graph) == []


async def test_a_folder_is_refused(d17_graph):
    engine, requests, provider, transcript, artifacts, cid, cfg = d17_graph
    local_file(d17_graph, "placeholder")
    folder = Path(cfg.tools.local_working_dir) / "folder"
    folder.mkdir()
    seen = await run_tool(d17_graph, "post_file", {"host": "localhost", "path": str(folder)})
    assert "Failed to read file:" in seen and "Is a directory" in seen
    assert posted(d17_graph) == []


async def test_missing_and_unreadable_files_keep_their_answers(d17_graph):
    engine, requests, provider, transcript, artifacts, cid, cfg = d17_graph
    local_file(d17_graph, "placeholder")
    missing = Path(cfg.tools.local_working_dir) / "missing.txt"
    seen = await run_tool(d17_graph, "post_file", {"host": "localhost", "path": str(missing)})
    assert f"File not found: {missing}" in seen
    if os.geteuid() != 0:
        locked = local_file(d17_graph, "locked.txt", b"secret")
        locked.chmod(0)
        try:
            seen = await run_tool(d17_graph, "post_file",
                                  {"host": "localhost", "path": str(locked)})
        finally:
            locked.chmod(0o600)
        assert f"Permission denied reading file: {locked}" in seen
    assert posted(d17_graph) == []
