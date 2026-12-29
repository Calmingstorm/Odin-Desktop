"""Posted audio metadata through Desktop delivery, without decoding any media."""
import json
import mimetypes
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.config.schema import ToolHost
from src.desktop.delivery import RequestContext
from src.tools.media_result import BinaryAttachment
from tests.test_desktop_post_file_retained import artifact_bytes, posted, run_tool
from tests.test_desktop_post_file_retained import d17_graph as engine_graph

d17_graph = engine_graph
DATA = b"not media; descriptor fixture only"


@pytest.mark.parametrize("mime", [
    "audio/wav", "audio/mpeg", "audio/ogg", "audio/webm", "audio/flac", "audio/mp4",
    "audio/webm; codecs=opus", "audio/x-wav", "text/plain; charset=utf-8",
])
async def test_retained_file_keeps_its_stored_type(d17_graph, mime):
    engine, requests, _, _, _, cid, _ = d17_graph
    owner = requests.authority.owner_id
    executor = engine.deps.tool_executor
    kind = "audio" if mime.startswith("audio/") else "resource"
    reference = executor.retain_attachments(
        [BinaryAttachment(data=DATA, media_type=mime, content_index=1, kind=kind)],
        tool_name="read_file", user_id=owner, channel_id=cid)
    manifest = reference["retrieval"]["arguments"]["cursor"]
    snapshot, _ = executor._ensure_output_store().read(
        manifest, owner=owner, channel=cid, authorize=lambda tool, hosts: True)
    [entry] = json.loads(snapshot.text)["attachments"]
    cursor = entry["retrieval"]["arguments"]["cursor"]
    await run_tool(d17_graph, "post_file", {"attachment": cursor})
    [(_, artifact)] = posted(d17_graph)
    assert artifact_bytes(d17_graph, artifact) == DATA
    assert (artifact["kind"], artifact["mime"], artifact["available"]) == ("file", mime, True)


@pytest.mark.parametrize(("suffix", "mime"), [
    ("wav", "audio/wav"), ("mp3", "audio/mpeg"), ("M4A", "audio/mp4"),
    ("aac", "audio/aac"), ("ogg", "audio/ogg"), ("oga", "audio/ogg"),
    ("opus", "audio/ogg"), ("FLAC", "audio/flac"), ("weba", "audio/webm"),
    ("webm", "video/webm"), ("unknown", "application/octet-stream"),
])
async def test_host_file_without_system_mime_lists(d17_graph, monkeypatch, suffix, mime):
    engine, _, _, _, _, _, cfg = d17_graph
    engine.deps.tool_executor.host_registry.publish({"localhost": ToolHost(address="localhost")})
    path = Path(cfg.tools.local_working_dir) / f"take.1.{suffix}"
    path.write_bytes(DATA)
    monkeypatch.setattr(mimetypes, "guess_type", lambda name: (None, None))
    await run_tool(d17_graph, "post_file", {"host": "localhost", "path": str(path)})
    [(_, artifact)] = posted(d17_graph)
    assert (artifact["name"], artifact["kind"], artifact["mime"]) == (path.name, "file", mime)
    assert artifact_bytes(d17_graph, artifact) == DATA


@pytest.mark.parametrize(("name", "explicit", "expected"), [
    ("take.OGG", None, "audio/ogg"),
    ("take.webm", "audio/webm", "audio/webm"),
    ("take.webm", None, "video/webm"),
    ("take.txt", None, "text/plain"),
])
async def test_stream_type_and_position(d17_graph, monkeypatch, name, explicit, expected):
    _, requests, _, _, _, cid, _ = d17_graph
    context = RequestContext(cid, "stream", 1, requests.authority.owner_id)
    monkeypatch.setattr(mimetypes, "guess_type", lambda name: ("text/plain", None))
    stream = BytesIO(b"skip" + DATA)
    stream.seek(4)
    file = SimpleNamespace(filename=name, fp=stream, mime=explicit)
    [artifact] = requests.delivery.artifact_converter(context, [file])
    assert stream.tell() == 4
    assert (artifact["kind"], artifact["mime"]) == ("file", expected)
    assert artifact_bytes(d17_graph, artifact) == DATA
