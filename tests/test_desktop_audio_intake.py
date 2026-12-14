"""Desktop 1.11.0: a picked WebM or MP4 is heard as audio only when its streams are audio only.

The decision runs over a stand-in probe (the JSON ffprobe writes), so it needs no FFmpeg; the
last cases run the real sandboxed probe on synthetic media where the worker is available, as
Odin's own preparation tests do, and skip elsewhere.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import threading
import time
import wave
from pathlib import Path

import pytest

from src.audio._worker import _StartError, _StoppedError
from src.audio.prepare import prepare
from src.desktop import audio_intake
from src.desktop.attachments import VerifiedAttachment


def picked(name: str, mime: str = "application/octet-stream",
           data: bytes = b"media") -> VerifiedAttachment:
    return VerifiedAttachment(name, mime, len(data), data)


def probe_says(monkeypatch, streams=None, *, error: BaseException | None = None):
    """The sandboxed ffprobe's stand-in: writes these streams, or fails as given."""
    calls = []

    def run(program, args, *, source, output, diagnostics, output_limit, stop, **_rest):
        source.seek(0)
        calls.append({"program": program, "args": args, "data": source.read(),
                      "limit": output_limit})
        if error is not None:
            raise error
        output.write(json.dumps({"streams": streams}).encode())

    monkeypatch.setattr(audio_intake, "_run", run)
    return calls


@pytest.mark.parametrize("streams,heard", [
    ([{"codec_type": "audio"}], True),
    ([{"codec_type": "audio", "disposition": {"attached_pic": 0}}], True),
    # Cover art is a picture, not a video.
    ([{"codec_type": "video", "disposition": {"attached_pic": 1}}, {"codec_type": "audio"}], True),
    ([{"codec_type": "video", "disposition": {"attached_pic": 0}}, {"codec_type": "audio"}], False),
    ([{"codec_type": "video"}], False),
    ([{"codec_type": "data"}], False),
    ([], False),
])
async def test_only_audio_streams_make_a_picked_webm_or_mp4_audio(monkeypatch, streams, heard):
    for name, audio_type in (("clip.webm", "audio/webm"), ("CLIP.MP4", "audio/mp4")):
        calls = probe_says(monkeypatch, streams)
        stream = picked(name, data=b"bytes of " + name.encode())
        result = await audio_intake.as_audio(stream)
        assert result.content_type == (audio_type if heard else "application/octet-stream")
        assert (result.filename, result.size, await result.read()) == (
            stream.filename, stream.size, await stream.read())
        (call,) = calls
        assert call["program"] == "ffprobe" and call["data"] == await stream.read()
        assert "stream=codec_type:stream_disposition=attached_pic" in call["args"]
        assert call["limit"] == 64 * 1024


async def test_a_declared_video_type_is_probed_too_and_an_audio_type_or_other_file_never(
        monkeypatch):
    calls = probe_says(monkeypatch, [{"codec_type": "audio"}])
    relabelled = await audio_intake.as_audio(picked("x.webm", "video/webm"))
    assert relabelled.content_type == "audio/webm"
    assert len(calls) == 1
    for unchanged in (picked("x.webm", "audio/webm"), picked("x.webm", "Audio/WebM; codecs=opus"),
                      picked("x.ogg"), picked("x.mkv"), picked("x.mov", "video/quicktime"),
                      picked("webm"), picked("notes.txt", "text/plain")):
        assert await audio_intake.as_audio(unchanged) is unchanged
    assert len(calls) == 1
    assert audio_intake.ambiguous(picked("dir.v2/Take 1.WebM"))


@pytest.mark.parametrize("error", [
    ValueError("Audio is unsupported, damaged, encrypted, or exceeded worker limits."),
    _StartError("The isolated audio worker is unavailable on this host.", "worker startup"),
    _StoppedError(), OSError("no space"),
])
async def test_a_probe_that_fails_keeps_odins_reading(monkeypatch, error):
    probe_says(monkeypatch, error=error)
    stream = picked("clip.webm")
    assert await audio_intake.as_audio(stream) is stream


@pytest.mark.parametrize("answer", [b"", b"not json", b"{}", b'{"streams": [{"kind": "audio"}]}',
                                    b'{"streams": 3}', b'{"streams": [7]}'])
async def test_a_probe_answer_that_is_not_streams_keeps_odins_reading(monkeypatch, answer):
    def run(program, args, *, output, **_rest):
        output.write(answer)

    monkeypatch.setattr(audio_intake, "_run", run)
    stream = picked("clip.mp4")
    assert await audio_intake.as_audio(stream) is stream


async def test_cancelling_stops_the_probe_and_waits_for_it(monkeypatch):
    started, seen = threading.Event(), []

    def run(program, args, *, stop, **_rest):
        started.set()
        while not stop.is_set():
            time.sleep(0.005)
        seen.append("stopped")
        raise _StoppedError

    monkeypatch.setattr(audio_intake, "_run", run)
    task = asyncio.ensure_future(audio_intake.as_audio(picked("clip.webm")))
    while not started.is_set():
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The worker saw the stop before the cancel left, and its slot is free again.
    assert seen == ["stopped"]
    assert audio_intake._SLOTS.acquire(blocking=False)
    audio_intake._SLOTS.release()


def _wav(frames: int = 8000, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not-compressed"))
        wav.writeframes(b"".join((i % 127).to_bytes(2, "little") for i in range(frames)))
    return buf.getvalue()


@pytest.fixture(scope="module")
def real_worker() -> None:
    try:
        asyncio.run(prepare(_wav(800)))
    except ValueError as exc:
        if "isolated audio worker" not in str(exc) or os.environ.get("ODIN_REQUIRE_AUDIO_WORKER"):
            pytest.fail(str(exc))
        pytest.skip("Linux bubblewrap/FFmpeg audio worker unavailable on this test host")


def _encode(tmp: Path, suffix: str, *args: str) -> bytes:
    source, dest = tmp / "input.wav", tmp / f"output.{suffix}"
    source.write_bytes(_wav())
    subprocess.run(["/usr/bin/ffmpeg", "-hide_banner", "-v", "error", "-y", "-i", str(source),
                    *args, str(dest)], check=True, capture_output=True)
    return dest.read_bytes()


async def test_the_real_probe_hears_audio_only_webm_and_mp4_and_keeps_a_video(
        tmp_path: Path, real_worker: None):
    webm = _encode(tmp_path, "webm", "-c:a", "libopus")
    mp4 = _encode(tmp_path, "mp4", "-c:a", "aac")
    video = _encode(tmp_path, "mp4", "-f", "lavfi", "-i", "color=c=black:s=32x32:r=10:d=1",
                    "-map", "1:v", "-map", "0:a", "-c:v", "mpeg4", "-c:a", "aac")
    for name, data, heard in (("take.webm", webm, "audio/webm"), ("take.mp4", mp4, "audio/mp4"),
                              ("movie.mp4", video, "application/octet-stream")):
        assert (await audio_intake.as_audio(picked(name, data=data))).content_type == heard
    # The probe decides whether it is audio; the type follows the name, and preparation then
    # reads the real format from the bytes.
    misnamed = await audio_intake.as_audio(picked("misnamed.mp4", data=webm))
    assert misnamed.content_type == "audio/mp4"
