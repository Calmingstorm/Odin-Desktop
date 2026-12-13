#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p out/windows-x64 source
image=$(docker build --platform linux/amd64 --load --quiet - < Dockerfile)
exec docker run --rm --platform linux/amd64 --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$PWD,dst=/recipe,readonly" \
    --mount "type=bind,src=$PWD/out/windows-x64,dst=/recipe/out/windows-x64" \
    --mount "type=bind,src=$PWD/source,dst=/recipe/source" \
    -e "BUILDER_IMAGE=$image" -e "JOBS=${JOBS:-8}" \
    "$image" python3 build.py windows-x64
