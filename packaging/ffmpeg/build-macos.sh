#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
clang=$(xcrun --sdk macosx --find clang)
export PATH="${clang%/*}:$PATH"
exec python3 build.py macos-arm64
