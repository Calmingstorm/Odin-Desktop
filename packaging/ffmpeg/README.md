# Desktop FFmpeg audio tools

Run these commands in `packaging/ffmpeg/`. These are standalone programs, not
libraries linked into Desktop. Linux Desktop still uses the system tools.

| Command | Host and prerequisites | Output under `out/` |
| --- | --- | --- |
| `./build-macos.sh` | Native Apple Silicon, Xcode 26 installed and selected, Python 3.9+, `curl`, `tar` with xz, GnuPG (`gpg` and `gpgv`) | `macos-arm64/` (deployment target 26.0) |
| `./build-windows.sh` | Linux x64, Bash and Docker with BuildKit; no host toolchain or package installation | `windows-x64/` (`x86_64-w64-mingw32`) |
| `./build-linux.sh` | Qualification only: Linux x64, GCC, binutils, GNU make, Python 3.9+, `curl`, `tar`, `xz`, `gpg`, `gpgv` | `linux-x64/` |

`JOBS` sets make parallelism (default 8). Windows uses the digest-pinned Debian
base, dated Debian snapshot and exact MinGW packages in `Dockerfile`. APT still
checks the archive signatures and package hashes; the snapshot's freshness
expiry is disabled. The build runs as the caller's UID/GID with the recipe
mounted read-only and only the output and source cache writable on the host.
An absent cross `pkg-config` is expected: no external codecs are used.

On success `manifest.json` records the target, compiler and tools, source pin,
configure command, executable SHA-256s, direct dependencies and notices.
Consume only successful builds and verify the hashes. Ship the two executables
and **all** files listed in `licenses`. These hashes precede app signing; record
the actual shipped hashes separately. Key build caches on the whole recipe,
source pin, target and toolchain (including Xcode and SDK), not just the version.

## Source and component contract

`build.py` pins [FFmpeg 7.1.6](https://ffmpeg.org/releases/ffmpeg-7.1.6.tar.xz),
SHA-256 `d1406dea139dba8b99409d78222272fe25fe30cc5dad7e11c70874f45e4ed17f`.
The [signing key](https://ffmpeg.org/ffmpeg-devel.asc) and
[detached signature](https://ffmpeg.org/releases/ffmpeg-7.1.6.tar.xz.asc) are
committed verbatim. Check the [published fingerprint](https://ffmpeg.org/download.html)
`FCF986EA15E6E293A5644F10B4322F04D67658D8` when updating. The build hashes
both files, verifies the tarball digest and requires a good signature **and**
that exact signer in a temporary keyring before extraction. It does this again
on every hit in `source/`. A bad cache entry fails rather than silently refreshing.

One allowlist drives all targets. FFmpeg libraries are static; OS libraries
are not bundled. `check_config` checks the generated headers, including the
small set of extra filters, muxer and bitstream filter implied by the CLI and
`ipod`. No network, `file:` protocol, video decoders, capture devices, GPL,
version-3-only or nonfree components. Demuxing video to select audio doesn't
require decoding pictures. Only `fd:` and `pipe:` are registered. This limits
the command-line tools but does not replace a sandbox.

**Attachment recognition is not format admission.** Odin v4.34.0 (`1c99cfa3`)
recognizes `.aac`, `.amr` and `.wma`, but `src/audio/prepare.py::_FORMATS`
excludes the `aac` (ADTS), `amr` and `asf` demuxers. The bundle includes them.
Smoke first proves rejection under the exact engine whitelist, then separately
proves decoding with the relevant format allowed. AAC in M4A/MP4 and M4B via
`mov` work with the unchanged whitelist. Changing policy belongs in the engine.

## Native qualification

```sh
./build-linux.sh
python3 smoke.py out/linux-x64/ffmpeg out/linux-x64/ffprobe
```

The default generator is **full host** `ffmpeg` on PATH, not the candidate.
Use `--generator /usr/bin/ffmpeg` to select it explicitly. The reference is
6.1.1 with lavfi, libmp3lame, libopus, libvorbis, libx264, libvpx,
libopencore_amrnb and libvo_amrwbenc. If another machine lacks those encoders,
generate once on the Linux test host and transfer the fixture directory, not
the generator. Use a fresh directory; no media is checked in.

```sh
python3 smoke.py --generate .work/fixtures
# On the Mac, after ./build-macos.sh:
python3 smoke.py --fixtures .work/fixtures out/macos-arm64/ffmpeg out/macos-arm64/ffprobe
# On Windows, from this directory with the cross-build and fixtures copied in:
py -3 smoke.py --fixtures .work/fixtures out/windows-x64/ffmpeg.exe out/windows-x64/ffprobe.exe
```

Rerun against the packaged pair. `smoke.py` uses real seekable standard handles,
never a media path in candidate argv. It checks the four `_capability` calls,
JSON metadata, framecrc batches, raw wrapping, both WAV widths, voice resampling,
packet/frame CSV and the packet sizes after all five `_COPY_MUXER` cuts, a live
WebM without duration, and extraction from MP4, MOV, Matroska and WebM. It is a
CLI contract test, **not** a sandbox, launch-budget or signing test.

Reference cross-build (unsigned, before packaging): two clean source builds
produced the same x64 PE hashes. Both import only KERNEL32, SHELL32, bcrypt and
msvcrt. These are observations, not a substitute for checking the release manifest.

```text
1e51080f0b698fd2cb23a1eaed40f8c1bd0a1b04e0103d192644a53c46acd993  ffmpeg.exe
7dbc23b73f5c1538a11320a4194185f69c54af50a316b19602a01d90e3dc64f1  ffprobe.exe
```

## Distribution checklist

1. Include `NOTICE`, `COPYING.LGPLv2.1` and, on Windows, the two runtime notices
   from the build. Preserve the notices and permission to modify and debug FFmpeg.
2. **At the same download location as every installer**, attach the exact
   `source/ffmpeg-7.1.6.tar.xz` produced or verified by the build, its `.asc`,
   the per-target manifests and this recipe from the shipping tag (for example,
   `git archive -o ffmpeg-recipe.zip HEAD packaging/ffmpeg` from the repo root).
   Link these assets in the GitHub release notes. Keep source access equivalent
   to binary access, including mirrors. An upstream link alone is not the plan.
3. The tarball contains the complete unmodified tools, libraries and build system.
   No Desktop objects are needed to relink them. To rebuild, put the archive in
   `source/` and use the matching entry point. For a modified build, unpack the
   verified tarball separately, edit it, run the manifest's configure command in
   that tree with the recorded toolchain, then `make ffmpeg ffprobe` (add `.exe`
   to each Windows target). If future releases patch FFmpeg, distribute those
   changes and the corresponding build instructions too.
