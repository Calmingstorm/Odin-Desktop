"""Qualify a standalone FFmpeg pair with Odin v4.34.0's descriptor-based argv."""

import argparse
import json
import struct
import subprocess
import tempfile
from pathlib import Path

# src/audio/prepare.py at 1c99cfa3. Keep this runnable without an engine checkout.
COMMON = ["-hide_banner", "-max_alloc", "67108864", "-v", "error"]
FORMATS = "wav,mp3,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,ogg,flac,aiff"
ENTRIES = ("stream=index,codec_type,codec_name,codec_tag_string,sample_fmt,sample_rate,"
           "channels,bits_per_raw_sample,bits_per_sample,initial_padding:"
           "stream_disposition=attached_pic:format=format_name,duration")
COPY = {
    "tone.mp3": ("mp3", "mp3"), "tone.m4a": ("aac", "ipod"),
    "tone.oga": ("vorbis", "ogg"), "tone.opus": ("opus", "ogg"),
    "tone.webm": ("opus", "webm"),
}
VIDEO = {"movie.mp4": "aac", "movie.mov": "pcm_s24le", "movie.mkv": "flac",
         "movie.webm": "opus"}
EXTRA = {"tone.aac": ("aac", "aac"), "nb.amr": ("amr", "amr_nb"),
         "wb.amr": ("amr", "amr_wb"), "tone.wma": ("asf", "wmav2")}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def generate(directory, generator):
    """The full *host* FFmpeg creates fixtures; the candidate never sees a path."""
    directory.mkdir(parents=True, exist_ok=True)
    print("Generator:", subprocess.check_output([generator, "-version"], text=True).splitlines()[0])
    base = [generator, "-v", "error", "-nostdin", "-f", "lavfi", "-i",
            "sine=frequency=997:sample_rate=48000:duration=2"]
    audio = {
        "tone.wav": ["pcm_s16le"], "wide.wav": ["pcm_s24le", "-ac", "2"],
        "tone.mp3": ["libmp3lame"], "tone.m4a": ["aac"], "tone.m4b": ["alac", "-f", "ipod"],
        "tone.oga": ["libvorbis"], "tone.opus": ["libopus"], "tone.webm": ["libopus"],
        "vorbis.webm": ["libvorbis"], "tone.mka": ["flac"], "tone.flac": ["flac"],
        "tone.aiff": ["pcm_s24be"], "tone.pcm": ["pcm_s16le", "-ar", "24000", "-f", "s16le"],
        "tone.aac": ["aac"], "tone.wma": ["wmav2"],
        "nb.amr": ["libopencore_amrnb", "-ar", "8000", "-b:a", "12.2k"],
        "wb.amr": ["libvo_amrwbenc", "-ar", "16000", "-b:a", "12.65k"],
    }
    for name, encoding in audio.items():
        subprocess.run([*base, "-c:a", *encoding, directory / name], check=True, timeout=30)
    # No seeks or length fixups, as with Electron's MediaRecorder. Assert absence below.
    live = subprocess.check_output([*base, "-c:a", "libopus", "-live", "1", "-f", "webm",
                                    "pipe:1"], timeout=30)
    (directory / "recorder.webm").write_bytes(live)
    for name, codec in VIDEO.items():
        webm = name.endswith(".webm")
        subprocess.run([*base, "-f", "lavfi", "-i", "color=size=64x64:rate=5:duration=2",
                        "-map", "1:v", "-map", "0:a", "-c:v", "libvpx" if webm else "libx264",
                        "-threads", "1", "-c:a", "libopus" if webm else codec, directory / name],
                       check=True, timeout=30)


def run(program, args, source=None, *, reject=False):
    # Reopen at offset zero every time. Both fd: endpoints must be regular files,
    # including stdout for seek-back writes of WAV, WebM and iPod headers.
    with tempfile.TemporaryFile() as out:
        with (source.open("rb") if source else tempfile.TemporaryFile()) as inp:
            proc = subprocess.run([program, *args], stdin=inp, stdout=out, stderr=subprocess.PIPE,
                                  timeout=30)
        if reject:
            require(proc.returncode and b"not on whitelist" in proc.stderr,
                    f"Expected the engine's format whitelist rejection for {source}: {proc.stderr}")
            return None
        require(not proc.returncode and not proc.stderr,
                f"{source}: {program} {args} failed ({proc.returncode}): {proc.stderr!r}")
        out.seek(0)
        return out.read()


def capability(ffmpeg, ffprobe, work):
    # src/audio/_capability.py: the four readiness calls, including exact PCM bytes.
    pcm = b"\x01\x00\xff\xff" * 4
    wave = work / "probe.wav"
    wave.write_bytes(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(pcm), b"WAVE",
                                 b"fmt ", 16, 1, 1, 8000, 16000, 2, 16, b"data", len(pcm)) + pcm)
    args = ["-v", "error", "-protocol_whitelist", "fd", "-format_whitelist", "wav",
            "-fd", "0", "-i", "fd:"]
    for program, label in [(ffprobe, b"ffprobe"), (ffmpeg, b"ffmpeg")]:
        banner = run(program, ["-version"], wave).splitlines()[0]
        require(banner.startswith(label + b" version 7.1.6 "), f"Wrong binary: {banner!r}")
    codec = run(ffprobe, [*args, "-show_entries", "stream=codec_name", "-of", "csv=p=0"], wave)
    require(codec.strip() == b"pcm_s16le", "Built-in probe failed")
    decoded = run(ffmpeg, ["-nostdin", *args, "-map", "0:a:0", "-threads", "1", "-c:a",
                           "pcm_s16le", "-f", "s16le", "pipe:1"], wave)
    require(decoded == pcm, "Built-in PCM mismatch")
    for program in (ffprobe, ffmpeg):
        protocols = run(program, ["-hide_banner", "-protocols"]).split()
        require(protocols == b"Supported file protocols: Input: fd pipe Output: fd pipe".split(),
                f"Unexpected protocols: {protocols}")
    print("PASS readiness and fd/pipe only")


def inputs(raw=None, formats=FORMATS):
    selection = (["-f", "s16le", "-sample_rate", str(raw), "-ch_layout", "mono"]
                 if raw else ["-format_whitelist", formats])
    return ["-threads", "1", "-err_detect", "explode", "-protocol_whitelist", "fd",
            "-max_streams", "32", "-probesize", "8388608", "-analyzeduration", "5000000",
            *selection, "-fd", "0", "-i", "fd:"]


def probe_args(selection):
    return [*COMMON, *selection, "-of", "json", "-show_entries", ENTRIES]


class Suite:
    def __init__(self, ffmpeg, ffprobe, work):
        self.ffmpeg = ffmpeg
        self.ffprobe = ffprobe
        self.work = work

    def inspect(self, source, codec, *, raw=None, formats=FORMATS, video=False):
        selection = inputs(raw, formats)
        info = json.loads(run(self.ffprobe, probe_args(selection), source))
        streams = info["streams"]
        require([s["codec_type"] for s in streams] == (["video", "audio"] if video else ["audio"]),
                f"Unexpected streams in {source}: {info}")
        stream = streams[-1]
        require(stream["index"] == int(video) and stream["codec_name"] == codec
                and stream["sample_fmt"] and stream["channels"] > 0, f"{source}: {stream}")
        rate = int(stream["sample_rate"])
        report = run(self.ffmpeg, [*COMMON, "-nostdin", "-xerror", "-filter_threads", "1",
                     *selection, "-map", f"0:{stream['index']}", "-map_metadata", "-1", "-af",
                     "asetpts=N/SR/TB,asetnsamples=n=65536:p=0", "-threads", "1", "-c:a",
                     "pcm_s16le", "-f", "framecrc", "pipe:1"], source)
        count = 0
        rates = []
        for line in report.splitlines():
            if line.startswith(b"#sample_rate 0:"):
                rates.append(int(line.partition(b":")[2]))
            if not line.startswith(b"#"):
                index, _, _, frames, length, *_ = line.split(b",")
                require(int(index) == 0 and 0 < int(frames) <= 65536
                        and int(length) == int(frames) * stream["channels"] * 2, line)
                count += int(frames)
        require(rates == [rate] and count > 0, f"Invalid framecrc: {report!r}")
        return stream, count, info["format"]

    def convert(self, source, stream, start, end, *, raw=None, voice=False):
        rate = int(stream["sample_rate"])
        bits = int(stream.get("bits_per_raw_sample") or stream["bits_per_sample"])
        lossless = stream["codec_name"].startswith("pcm_") or stream["codec_name"] in {
            "flac", "alac", "wavpack"}
        codec = "pcm_s24le" if not voice and lossless and bits > 16 else "pcm_s16le"
        channels, hz = (1, 16000) if voice else (stream["channels"], rate)
        frames = ((end - start) * hz + rate - 1) // rate
        filters = f"atrim=start_sample={start}:end_sample={end},asetpts=N/SR/TB"
        if rate != hz:
            filters += f",apad=pad_len=512,aresample={hz},atrim=end_sample={frames}"
        data = run(self.ffmpeg, [*COMMON, "-nostdin", "-xerror", "-filter_threads", "1",
                   *inputs(raw), "-map", f"0:{stream['index']}", "-map_metadata", "-1",
                   "-map_chapters", "-1", "-af", filters, "-ac", str(channels), "-ar", str(hz),
                   "-threads", "1", "-fflags", "+bitexact", "-flags:a", "+bitexact", "-c:a",
                   codec, "-f", "wav", "-fd", "1", "fd:"], source)
        require(data.startswith(b"RIFF") and int.from_bytes(data[4:8], "little") == len(data) - 8,
                "WAV output was not finalized")
        part = self.work / "converted.wav"
        part.write_bytes(data)
        result, count, fmt = self.inspect(part, codec)
        require(count == frames and int(result["sample_rate"]) == hz
                and result["channels"] == channels and float(fmt["duration"]) > 0,
                f"{source}: wrong WAV window: {result}, {count} vs {frames}")
        if raw:
            require(data[44:] == source.read_bytes(), "PCM wrap changed samples")
        return codec

    def packets(self, source, stream):
        report = run(self.ffprobe, [*COMMON, *inputs(), "-select_streams", str(stream["index"]),
                     "-read_intervals", "%+#500000", "-show_entries",
                     "packet=size:frame=nb_samples", "-of", "csv"], source)
        rows = [row.split(b",") for row in report.splitlines()]
        sizes = [int(row[1]) for row in rows if row[0] == b"packet"]
        frames = [int(row[1]) for row in rows if row[0] == b"frame"]
        require(sizes and frames and min(sizes + frames) > 0, f"Bad packet report: {source}")
        return sizes

    def copy(self, source, stream, muxer, *, prefix=False):
        sizes = self.packets(source, stream)
        skip, packets = (0, len(sizes)) if prefix else (12, 35)
        require(len(sizes) >= skip + packets, f"Too few packets: {source}")
        options = []
        codec = stream["codec_name"]
        if skip or codec == "vorbis":
            options = ["-bsf:a", f"noise=amount=0:drop='lt(n,{skip})',"
                       "setts=pts=PTS-STARTPTS:dts=DTS-STARTDTS"]
            if muxer == "mp3":
                options += ["-write_xing", "0"]
        data = run(self.ffmpeg, [*COMMON, "-nostdin", "-xerror", *inputs(),
                   "-map", f"0:{stream['index']}", "-map_metadata", "-1", "-map_chapters", "-1",
                   "-c:a", "copy", *options, "-frames:a", str(packets), "-f", muxer,
                   "-fd", "1", "fd:"], source)
        part = self.work / "copy"
        part.write_bytes(data)
        result, count, fmt = self.inspect(part, codec)
        expected = {"ipod": "mov", "webm": "matroska"}.get(muxer, muxer)
        require(fmt["format_name"].split(",")[0] == expected and 0 < float(fmt["duration"]) <= 3
                and all(result[k] == stream[k] for k in ("channels", "sample_rate"))
                and self.packets(part, result) == sizes[skip:skip + packets],
                f"{source}: invalid {muxer} remux: {result}, {count} samples, {fmt}")
        if muxer == "ipod":
            require(data[4:12] == b"ftypM4A ", "Not a passthrough M4A")

    def test(self, directory):
        capability(self.ffmpeg, self.ffprobe, self.work)
        for name, codec in {"tone.wav": "pcm_s16le", "wide.wav": "pcm_s24le",
                            "tone.flac": "flac", "tone.aiff": "pcm_s24be", "tone.m4b": "alac",
                            "vorbis.webm": "vorbis", "tone.mka": "flac"}.items():
            path = directory / name
            stream, count, _ = self.inspect(path, codec)
            # WebM Vorbis can retain the final codec block's padding.
            padding = 1024 if codec == "vorbis" else 0
            require(96000 <= count <= 96000 + padding, f"{name}: got {count} samples")
            result = self.convert(path, stream, 301, 72103)
            if name == "wide.wav":
                require(result == "pcm_s24le", "24-bit path not exercised")
                self.convert(path, stream, 301, 72103, voice=True)
            print(f"PASS {name}: {count} samples, {result} WAV")
        raw = directory / "tone.pcm"
        stream, count, _ = self.inspect(raw, "pcm_s16le", raw=24000)
        require(count == 48000, f"Raw length: {count}")
        self.convert(raw, stream, 0, count, raw=24000)
        print("PASS raw mono s16le wrap, sample for sample")
        for name, (codec, muxer) in COPY.items():
            path = directory / name
            stream, _, _ = self.inspect(path, codec)
            self.copy(path, stream, muxer)
            print(f"PASS {name}: {codec} -> {muxer} mid-stream copy")
        live = directory / "recorder.webm"
        stream, count, fmt = self.inspect(live, "opus")
        require("duration" not in fmt and count == 96000, f"Not a live WebM: {fmt}, {count}")
        self.copy(live, stream, "webm", prefix=True)
        self.convert(live, stream, 0, count, voice=True)
        print("PASS durationless recorder WebM: decode, finalize, resample")
        for name, codec in VIDEO.items():
            path = directory / name
            stream, count, _ = self.inspect(path, codec, video=True)
            self.convert(path, stream, 0, count)
            print(f"PASS {name}: extracted stream 1 ({codec})")
        # Attachments recognize more suffixes than the v4.34.0 worker admits.
        # Prove the rejection first, then test the bundle's extra demuxers separately.
        for name, (fmt, codec) in EXTRA.items():
            path = directory / name
            run(self.ffprobe, probe_args(inputs()), path, reject=True)
            _, _, meta = self.inspect(path, codec, formats=fmt)
            require(meta["format_name"] == fmt, meta)
            print(f"PASS {name}: bundle decodes {codec}; engine whitelist rejects {fmt}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ffmpeg", nargs="?")
    parser.add_argument("ffprobe", nargs="?")
    parser.add_argument("--generator", default="ffmpeg", help="full host FFmpeg for fixtures")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--generate", type=Path, help="only generate fixtures for another machine")
    mode.add_argument("--fixtures", type=Path, help="use fixtures generated on another machine")
    args = parser.parse_args()
    if args.generate:
        if args.ffmpeg or args.ffprobe:
            parser.error("--generate does not take a candidate pair")
        generate(args.generate, args.generator)
        return
    if not args.ffmpeg or not args.ffprobe:
        parser.error("supply both candidate executables")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        directory = args.fixtures or work / "fixtures"
        if not args.fixtures:
            generate(directory, args.generator)
        Suite(args.ffmpeg, args.ffprobe, work).test(directory)


if __name__ == "__main__":
    main()
