#!/usr/bin/env bash
# Native qualification only. Linux Desktop still uses its system FFmpeg.
set -euo pipefail
cd "$(dirname "$0")"
exec python3 build.py linux-x64
