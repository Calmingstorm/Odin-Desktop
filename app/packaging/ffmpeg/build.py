"""Build the two standalone audio tools. Run via build-<platform>.sh."""

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VERSION = "7.1.6"
ARCHIVE = f"ffmpeg-{VERSION}.tar.xz"
URL = f"https://ffmpeg.org/releases/{ARCHIVE}"
SHA256 = "d1406dea139dba8b99409d78222272fe25fe30cc5dad7e11c70874f45e4ed17f"
SIGNER = "FCF986EA15E6E293A5644F10B4322F04D67658D8"
KEY = ROOT / "ffmpeg-devel.asc"
SIGNATURE = ROOT / (ARCHIVE + ".asc")
KEY_SHA256 = "397b3becedcd5a98769967ff1ff8501ddc89f8368b8f766e4701377d7dbaabe5"
SIG_SHA256 = "70059e1c3c48ccc11ab245c8d57c3d76b2ceb714ab797b0d4037346a1f15c1cd"

# FFmpeg configure identifiers, not extensions or the names printed by -formats.
# mov covers M4A/M4B/MP4; matroska covers WebM. No video decoder is needed to
# select a sound track. ipod and the CLI pull in additional mandatory components.
COMPONENTS = {
    "protocol": "fd,pipe",
    "demuxer": "wav,mp3,mov,matroska,ogg,flac,aiff,pcm_s16le,aac,amr,asf",
    "decoder": (
        "pcm_u8,pcm_s8,pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,pcm_f64le,"
        "pcm_s16be,pcm_s24be,pcm_s32be,pcm_f32be,pcm_f64be,pcm_alaw,pcm_mulaw,"
        "mp3float,aac,alac,opus,vorbis,flac,wavpack,ac3,eac3,amrnb,amrwb,"
        "wmav1,wmav2,wmapro,wmalossless,wmavoice"
    ),
    "parser": "mpegaudio,aac,opus,vorbis,flac,ac3,amr",
    "encoder": "pcm_s16le,pcm_s24le",
    "muxer": "pcm_s16le,framecrc,wav,mp3,ipod,ogg,webm",
    "bsf": "noise,setts,aac_adtstoasc",
    "filter": "asetnsamples,asetpts,atrim,apad,aresample",
}
COMMON = [
    "--disable-everything", "--disable-network", "--disable-autodetect",
    "--disable-doc", "--disable-debug", "--disable-avdevice", "--disable-swscale",
    "--disable-postproc", "--disable-iconv", "--disable-x86asm", "--disable-shared",
    "--enable-static",
    "--disable-gpl", "--disable-version3", "--disable-nonfree",
    "--disable-programs", "--enable-ffmpeg", "--enable-ffprobe",
    *(f"--enable-{kind}={names}" for kind, names in COMPONENTS.items()),
]


def output(*args):
    return subprocess.check_output(args, text=True).strip()


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check(path, expected):
    if digest(path) != expected:
        raise SystemExit(f"SHA-256 mismatch: {path.name}")


def verified_source(work):
    """Verify a private copy, even on cache hits. Never use a user keyring."""
    check(KEY, KEY_SHA256)
    check(SIGNATURE, SIG_SHA256)
    archive = work / ARCHIVE
    cached = ROOT / "source" / ARCHIVE
    if cached.exists():
        shutil.copyfile(cached, archive)
    else:
        subprocess.run(["curl", "-q", "--proto", "=https", "-fsSL", "--retry", "3",
                        "--max-time", "300", "-o", archive, URL], check=True)
    check(archive, SHA256)
    home = work / "gnupg"
    home.mkdir(mode=0o700)
    ring = home / "release.gpg"
    subprocess.run(["gpg", "--no-options", "--homedir", home, "--batch", "--dearmor",
                    "--output", ring, KEY], check=True)
    status = output("gpgv", "--homedir", home, "--keyring", ring, "--status-fd", "1",
                    SIGNATURE, archive)
    if re.findall(r"^\[GNUPG:\] VALIDSIG (\S+) ", status, re.M) != [SIGNER]:
        raise SystemExit("Wrong FFmpeg release signer")
    if not cached.exists():
        cached.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=cached.parent, delete=False) as tmp:
            shutil.copyfile(archive, tmp.name)
        os.replace(tmp.name, cached)
    subprocess.run(["tar", "-xf", archive, "-C", work], check=True)
    src = work / f"ffmpeg-{VERSION}"
    if (src / "RELEASE").read_text().strip() != VERSION:
        raise SystemExit("Unexpected FFmpeg release")
    check(ROOT / "COPYING.LGPLv2.1", digest(src / "COPYING.LGPLv2.1"))
    return src


def target_config(target):
    tools = {"make": output("make", "--version").splitlines()[0]}
    if target == "windows-x64":
        prefix = "x86_64-w64-mingw32-"
        cc = prefix + "gcc"
        # Strip at link time: a second PE strip pass can add a wall-clock timestamp.
        flags = ["--target-os=mingw32", "--arch=x86_64", "--enable-cross-compile",
                 "--cross-prefix=" + prefix, "--disable-pthreads", "--enable-w32threads",
                 "--disable-stripping", "--extra-ldflags=-static -Wl,--no-insert-timestamp,-s"]
        versions = output("dpkg-query", "-W", "gcc-mingw-w64-x86-64-win32",
                          "binutils-mingw-w64-x86-64", "mingw-w64-x86-64-dev")
        tools.update(image=os.environ["BUILDER_IMAGE"],
                     dockerfile_sha256=digest(ROOT / "Dockerfile"),
                     packages=dict(line.split("\t") for line in versions.splitlines()),
                     linker=output(prefix + "ld", "--version").splitlines()[0])
    elif target == "macos-arm64":
        if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
            raise SystemExit("Use native arm64 macOS, not Rosetta")
        cc = "clang"
        os.environ["SDKROOT"] = output("xcrun", "--sdk", "macosx", "--show-sdk-path")
        os.environ["MACOSX_DEPLOYMENT_TARGET"] = "26.0"
        flags = ["--arch=arm64", "--cc=clang", "--extra-cflags=-mmacosx-version-min=26.0",
                 "--extra-ldflags=-mmacosx-version-min=26.0"]
        tools.update(xcode=output("xcodebuild", "-version"),
                     sdk=output("xcrun", "--sdk", "macosx", "--show-sdk-version"))
        if not output(cc, "--version").startswith("Apple clang"):
            raise SystemExit("Use Xcode clang")
    else:
        if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
            raise SystemExit("Linux proof requires native x86_64 Linux")
        cc = "gcc"
        flags = ["--cc=gcc"]
        tools["linker"] = output("ld", "--version").splitlines()[0]
    tools.update(compiler=output(cc, "--version").splitlines()[0],
                 triple=output(cc, "-dumpmachine"))
    return tools, ["./configure", *COMMON, *flags]


def windows_argv(src):
    """Use CRT argv for the worker's ASCII options and inherited media handles."""
    # CommandLineToArgvW imports SHELL32, which needs desktop access at startup.
    # Keep the generated make feature flag in sync with the C header.
    changes = {}
    for name, before, after in (
        ("config.h", "#define HAVE_COMMANDLINETOARGVW 1", "#define HAVE_COMMANDLINETOARGVW 0"),
        ("ffbuild/config.mak", "HAVE_COMMANDLINETOARGVW=yes", "!HAVE_COMMANDLINETOARGVW=yes"),
    ):
        path = src / name
        text = path.read_text()
        if [line for line in text.splitlines() if "HAVE_COMMANDLINETOARGVW" in line] != [before]:
            raise SystemExit(f"Expected exactly one {before!r} in {name}")
        text = text.replace(before, after)
        changes[name] = {"from": before, "to": after}
        if name == "ffbuild/config.mak":
            text, count = re.subn(r"(?<=[=\s])-lshell32(?=\s|$)", "", text)
            if "-lshell32" in text.lower():
                raise SystemExit(f"Unexpected -lshell32 reference in {name}")
            changes[name]["removed"] = {"-lshell32": count}
        path.write_text(text)
    return changes


def check_config(src):
    # configure can just warn and succeed when an --enable-* switch has no effect.
    pattern = re.compile(r"^#define CONFIG_(\w+) 1$", re.M)
    components = set(pattern.findall((src / "config_components.h").read_text()))
    enabled = components | set(pattern.findall((src / "config.h").read_text()))
    required = {"STATIC", "FFMPEG", "FFPROBE"}
    required.update(f"{name}_{kind}".upper() for kind, names in COMPONENTS.items()
                    for name in names.split(","))
    forbidden = {"NETWORK", "SHARED", "GPL", "VERSION3", "NONFREE", "FFPLAY", "DOC", "AVDEVICE"}
    # configure's implicit dependencies of ipod, mov and the ffmpeg CLI.
    implied = {"MOV_MUXER", "VP9_SUPERFRAME_BSF"}
    implied.update(f"{name}_FILTER" for name in
                   "AFORMAT ANULL CROP FORMAT HFLIP NULL ROTATE TRANSPOSE TRIM VFLIP".split())
    unexpected = components - required - implied
    if required - enabled or enabled & forbidden or unexpected:
        raise SystemExit(f"Invalid FFmpeg configuration: missing {sorted(required - enabled)}, "
                         f"unexpected {sorted(unexpected | (enabled & forbidden))}")


def dependencies(target, path):
    if target == "windows-x64":
        report = output("x86_64-w64-mingw32-objdump", "-p", path)
        imports = re.findall(r"DLL Name: (\S+)", report)
        # Permit only the worker's known non-GUI imports. objdump's DLL list
        # covers normal imports, so require an empty delay-import directory too.
        system = {"kernel32.dll", "msvcrt.dll", "bcrypt.dll"}
        if ("file format pei-x86-64" not in report or not imports
                or not re.search(r"^Entry d\s+0+\s+0+\s+Delay Import Directory$", report, re.M)
                or set(map(str.lower, imports)) - system):
            raise SystemExit(f"Unexpected Windows target or dependencies: {path}: {imports}")
        return sorted(imports)
    if target == "macos-arm64":
        lines = output("otool", "-L", path).splitlines()[1:]
        libs = [line.strip().split(" (", 1)[0] for line in lines]
        if output("lipo", "-archs", path) != "arm64" or not libs or not all(
                lib.startswith(("/usr/lib/", "/System/Library/")) for lib in libs):
            raise SystemExit(f"Unexpected macOS target or dependencies: {path}: {libs}")
        return libs
    return re.findall(r"\(NEEDED\).*?\[(.*?)\]", output("readelf", "-d", path))


def notices(target, dest):
    files = {name: ROOT / name for name in ("NOTICE", "COPYING.LGPLv2.1")}
    if target == "windows-x64":
        docs = Path("/usr/share/doc")
        files["COPYING.mingw-w64"] = docs / "mingw-w64-x86-64-dev/copyright"
        files["COPYING.gcc-runtime"] = docs / "gcc-mingw-w64-x86-64-win32-runtime/copyright"
    for name, source in files.items():
        shutil.copyfile(source, dest / name)
    return {name: digest(dest / name) for name in files}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=["windows-x64", "macos-arm64", "linux-x64"])
    target = parser.parse_args().target
    os.environ["LC_ALL"] = "C"
    jobs = int(os.environ.get("JOBS", "8"))
    if jobs < 1:
        raise SystemExit("JOBS must be positive")
    tools, configure = target_config(target)
    dest = ROOT / "out" / target
    dest.mkdir(parents=True, exist_ok=True)
    manifest = dest / "manifest.json"
    manifest.unlink(missing_ok=True)
    suffix = ".exe" if target == "windows-x64" else ""
    programs = ["ffmpeg" + suffix, "ffprobe" + suffix]
    with tempfile.TemporaryDirectory(prefix="odin-ffmpeg-") as tmp:
        src = verified_source(Path(tmp))
        subprocess.run(configure, cwd=src, check=True)
        post_configure = windows_argv(src) if target == "windows-x64" else None
        check_config(src)
        subprocess.run(["make", f"-j{jobs}", *programs], cwd=src, check=True)
        imports = {name: dependencies(target, src / name) for name in programs}
        for name in programs:
            shutil.copy2(src / name, dest / name)
        data = {
            "version": VERSION, "target": target, "tarball_url": URL, "tarball_sha256": SHA256,
            "signature_sha256": SIG_SHA256, "signer_fingerprint": SIGNER,
            "configure": shlex.join(configure), "toolchain": tools, "dependencies": imports,
            "sha256": {name: digest(dest / name) for name in programs},
            "licenses": notices(target, dest),
        }
        if post_configure is not None:
            data["post_configure"] = post_configure
        manifest.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
        print(manifest.read_text())


if __name__ == "__main__":
    main()
