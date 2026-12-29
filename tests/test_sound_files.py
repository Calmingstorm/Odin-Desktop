"""Joining and raising OpenAI Sound's audio, with small synthetic clips."""

from __future__ import annotations

import errno
import io
import os
import stat
import struct
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from src.tools.sound import files
from src.tools.sound.files import Wav, WavError, join, read_unchanged, read_wav, write_wav


def tone(peak: float, frames: int = 4800) -> Wav:
    wave_form = np.sin(np.arange(frames) * 0.05) * peak * 32767
    samples = np.repeat(np.rint(wave_form).astype("<i2"), 2)
    return Wav(48000, 2, samples.tobytes())


def peak(audio: Wav | bytes) -> float:
    pcm = audio.pcm if isinstance(audio, Wav) else audio
    return float(np.abs(np.frombuffer(pcm, "<i2").astype(int)).max()) / 32768


def float_wav(samples: np.ndarray, *, extensible: bool = False) -> bytes:
    body = samples.astype("<f4").tobytes()
    form = struct.pack("<HHIIHH", 0xFFFE if extensible else 3, 1, 24000, 96000, 4, 32)
    if extensible:
        form += struct.pack("<HHIH", 22, 32, 0, 3) + b"\0" * 14
    chunks = b"fmt " + struct.pack("<I", len(form)) + form
    chunks += b"LIST" + struct.pack("<I", 3) + b"odd\0"  # an odd chunk is padded
    chunks += b"data" + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE" + chunks


def test_a_quiet_clip_is_raised_to_just_below_full():
    raised, gain = join(tone(0.05))
    assert peak(raised) == pytest.approx(10 ** (-1.5 / 20), abs=0.001)
    assert gain == pytest.approx(16.8, abs=0.1)
    assert raised.seconds == pytest.approx(0.1)


def test_a_loud_clip_is_left_alone_and_near_silence_is_not_blown_up():
    loud = tone(0.95)
    assert join(loud) == (loud, 1.0)
    _, gain = join(tone(0.0005))
    assert gain == pytest.approx(10 ** 1.5)
    assert join(Wav(48000, 2, b"\0" * 400))[0].pcm == b"\0" * 400


def test_the_new_part_gets_the_clips_volume_and_the_old_part_stays_as_it_was():
    base, gain = join(tone(0.05))
    whole, level = join(tone(0.02), base, gain)
    assert level == gain
    assert whole.pcm.startswith(base.pcm)
    assert peak(whole.pcm[len(base.pcm):]) == pytest.approx(0.02 * gain, abs=0.001)


def test_a_louder_new_part_lowers_the_whole_clip_instead_of_distorting():
    base, gain = join(tone(0.05))
    whole, level = join(tone(0.5), base, gain)
    assert level < gain
    assert peak(whole) == pytest.approx(10 ** (-1.5 / 20), abs=0.001)
    assert peak(whole.pcm[:len(base.pcm)]) == pytest.approx(0.05 * level, abs=0.001)


def test_parts_of_another_format_are_not_joined():
    with pytest.raises(WavError, match="another WAV format"):
        join(Wav(24000, 1, b"\1\0"), tone(0.1), 1.0)


@pytest.mark.parametrize("extensible", [False, True])
def test_a_float_sample_is_raised_before_it_is_rounded(extensible):
    quiet = np.sin(np.arange(2400) * 0.05) * 0.002
    audio = read_wav(float_wav(np.append(quiet, np.nan), extensible=extensible))
    assert (audio.rate, audio.channels) == (24000, 1)
    # Rounded first, a peak of 65 steps would be left: the detail would be lost.
    assert len(set(np.frombuffer(audio.pcm, "<i2").tolist())) > 1000


def test_reading_what_was_written_gives_the_same_audio(tmp_path):
    audio, target = tone(0.4), tmp_path / "sound" / "clip.wav"
    digest = write_wav(target, audio)
    assert read_unchanged(target, digest) == audio
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700
    assert [item.name for item in target.parent.iterdir()] == ["clip.wav"]
    with wave.open(str(target)) as other:  # any other program can read it
        assert (other.getframerate(), other.getnchannels()) == (48000, 2)
        assert other.readframes(other.getnframes()) == audio.pcm


def test_an_edited_or_missing_copy_is_not_ours(tmp_path):
    target = tmp_path / "clip.wav"
    digest = write_wav(target, tone(0.4))
    target.write_bytes(b"a local edit")
    assert read_unchanged(target, digest) is None
    assert read_unchanged(tmp_path / "none.wav", digest) is None


@pytest.fixture
def sound_os(monkeypatch):
    # Keep simulated filesystem behavior local to Sound, not pathlib or pytest.
    local = SimpleNamespace(**vars(os))
    monkeypatch.setattr(files, "os", local)
    return local


def test_cleanup_skips_missing_paths_directories_and_swapped_files(tmp_path, sound_os):
    target = tmp_path / "clip.wav"
    audio = tone(0.4)
    digest = write_wav(target, audio)
    files.remove_unchanged(tmp_path / "gone.wav", digest)
    files.remove_unchanged(tmp_path, digest)
    assert tmp_path.is_dir() and read_unchanged(tmp_path, digest) is None

    # Even identical audio must survive if the open handle belongs to another file.
    other = tmp_path / "other.wav"
    other.write_bytes(target.read_bytes())
    sound_os.fstat = Mock(return_value=other.stat())
    files.remove_unchanged(target, digest)
    assert read_unchanged(target, digest) == audio


def test_failed_inspection_closes_the_new_file(tmp_path, sound_os):
    sound_os.fstat = Mock(side_effect=OSError("cannot inspect"))
    sound_os.close = Mock(wraps=os.close)
    with pytest.raises(OSError, match="cannot inspect"):
        write_wav(tmp_path / "clip.wav", tone(0.4))
    sound_os.close.assert_called_once_with(*sound_os.fstat.call_args.args)


def test_vanished_file_does_not_hide_the_write_error(tmp_path, monkeypatch):
    @contextmanager
    def failed_flush(fd, mode):
        with open(fd, mode) as out:
            yield out
        # Close first so the name can vanish on Windows too.
        [part] = tmp_path.iterdir()
        part.unlink()
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(files, "open", failed_flush, raising=False)
    with pytest.raises(OSError) as error:
        write_wav(tmp_path / "clip.wav", tone(0.4))
    assert error.value.errno == errno.ENOSPC and not list(tmp_path.iterdir())


def test_windows_publish_preserves_the_first_copy(tmp_path, sound_os):
    def rename(source, destination):
        if destination.exists():
            raise FileExistsError
        os.rename(source, destination)

    sound_os.name, sound_os.rename = "nt", Mock(side_effect=rename)
    target = tmp_path / "clip.wav"
    digest = write_wav(target, tone(0.4))
    with pytest.raises(FileExistsError):
        write_wav(target, tone(0.3))
    assert sound_os.rename.call_count == 2
    assert read_unchanged(target, digest) == tone(0.4)
    assert list(tmp_path.iterdir()) == [target]


def test_two_writers_of_one_clip_do_not_disturb_each_other(tmp_path, monkeypatch):
    publish = "rename" if os.name == "nt" else "link"
    both, commit = threading.Barrier(2, timeout=5), getattr(os, publish)

    def together(source, target):
        both.wait()
        commit(source, target)

    monkeypatch.setattr(os, publish, together)
    with ThreadPoolExecutor(2) as pool:
        attempts = {pool.submit(write_wav, tmp_path / "clip.wav", tone(p)): p for p in (0.4, 0.3)}
        [winner] = [item for item in attempts if item.exception() is None]
        [loser] = [item for item in attempts if isinstance(item.exception(), FileExistsError)]
    assert winner != loser
    assert read_unchanged(tmp_path / "clip.wav", winner.result()) == tone(attempts[winner])
    assert [item.name for item in tmp_path.iterdir()] == ["clip.wav"]


@pytest.mark.skipif(os.name == "nt", reason="Windows publishes by rename")
@pytest.mark.parametrize("refusal", [errno.EPERM, errno.ENOTSUP])
@pytest.mark.parametrize("replaced", [False, True])
def test_full_disk_during_exclusive_fallback(tmp_path, monkeypatch, refusal, replaced):
    target = tmp_path / "clip.wav"

    def refuse_link(source, destination):
        assert destination == target
        raise OSError(refusal, os.strerror(refusal))

    @contextmanager
    def full_disk(fd, mode):
        with open(fd, mode) as out:
            def partial_write(data):
                assert os.path.samestat(os.fstat(fd), target.stat())
                out.write(data[:4])
                out.flush()
                if replaced:
                    target.unlink()
                    target.write_bytes(b"user replacement")
                raise OSError(errno.ENOSPC, "No space left on device")

            yield Mock(wraps=out, write=partial_write) if target.exists() else out

    monkeypatch.setattr(os, "link", refuse_link)
    monkeypatch.setattr(files, "open", full_disk, raising=False)
    with pytest.raises(OSError) as error:
        write_wav(target, tone(0.4))
    assert error.value.errno == errno.ENOSPC
    assert list(tmp_path.iterdir()) == ([target] if replaced else [])
    if replaced:
        assert target.read_bytes() == b"user replacement"


def test_a_failed_publish_does_not_retry_an_occupied_name(tmp_path, monkeypatch):
    def occupied(*_args):
        raise FileExistsError(errno.EEXIST, "File exists")

    monkeypatch.setattr(os, "rename" if os.name == "nt" else "link", occupied)
    with pytest.raises(FileExistsError):
        write_wav(tmp_path / "clip.wav", tone(0.4))
    assert not list(tmp_path.iterdir())


def _pcm_wav(width: int) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as out:
        out.setparams((1, width, 48000, 0, "NONE", ""))
        out.writeframes(b"\0" * width * 10)
    return buffer.getvalue()


@pytest.mark.parametrize("data", [
    b"", b"<html>expired</html>", b"RIFF\0\0\0\0WAVE", _pcm_wav(3), _pcm_wav(2)[:44],
])
def test_anything_else_is_refused(data):
    with pytest.raises(WavError):
        read_wav(data)
