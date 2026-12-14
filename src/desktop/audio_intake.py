"""Desktop 1.11.0: which picked WebM and MP4 files are audio.

The app's file picker and drop target name a file's type from its extension, and WebM and MP4
carry audio as often as video. Odin's processor takes those extensions as video unless the
type says audio, so a picked audio-only WebM (a recording from another app, say) was kept as a
video and never heard. Its streams decide instead: the same sandboxed ffprobe that prepares
audio reports them, and only a file with an audio stream and no video stream (cover art aside)
is passed on as audio. Anything that cannot be probed keeps Odin's reading, so real video stays
opt-in for listening (analyze_audio extract_audio=true) and nothing is ever guessed audio.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from threading import Event

from ..audio._worker import _run, _StoppedError
from ..audio.prepare import _COMMON, _SLOTS, _input
from .platform.media_files import TemporaryFile

# The containers that carry either, and the audio type each is passed on with.
AMBIGUOUS = {".webm": "audio/webm", ".mp4": "audio/mp4"}
_PROBE_OUTPUT = 64 * 1024


def _extension(filename: str) -> str:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[name.rfind("."):] if "." in name else ""


def ambiguous(stream) -> bool:
    """A WebM or MP4 whose declared type does not already say audio."""
    media_type = (stream.content_type or "").partition(";")[0].strip().lower()
    return _extension(stream.filename) in AMBIGUOUS and not media_type.startswith("audio/")


def _audio_only(data: bytes, stop: Event) -> bool:
    with TemporaryFile() as source, TemporaryFile() as output, TemporaryFile() as log:
        source.write(data)
        _run("ffprobe", [*_COMMON, *_input(None), "-of", "json", "-show_entries",
                         "stream=codec_type:stream_disposition=attached_pic"],
             source=source, output=output, diagnostics=log, output_limit=_PROBE_OUTPUT,
             stop=stop)
        output.seek(0)
        streams = json.load(output)["streams"]
    kinds = [(item["codec_type"], bool(item.get("disposition", {}).get("attached_pic")))
             for item in streams]
    return (any(kind == "audio" for kind, _ in kinds)
            and not any(kind == "video" and not cover for kind, cover in kinds))


async def as_audio(stream):
    """The stream relabelled as audio when its streams show it is audio only; otherwise the
    stream unchanged. A probe that fails, for any reason, changes nothing."""
    if not ambiguous(stream):
        return stream
    data = await stream.read()
    while not _SLOTS.acquire(blocking=False):
        await asyncio.sleep(0.025)
    stop = Event()

    def work() -> bool:
        try:
            return _audio_only(data, stop)
        finally:
            _SLOTS.release()

    pending = asyncio.create_task(asyncio.to_thread(work))
    try:
        audio = await asyncio.shield(pending)
    except asyncio.CancelledError:
        # As audio preparation: the worker is stopped and waited for before the cancel leaves.
        stop.set()
        await asyncio.gather(pending, return_exceptions=True)
        raise
    except (_StoppedError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return stream
    if not audio:
        return stream
    return replace(stream, content_type=AMBIGUOUS[_extension(stream.filename)])
