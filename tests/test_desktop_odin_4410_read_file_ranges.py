"""Odin 4.41.0's tests/test_read_file_ranges.py: the cases his 4.37.0 to 4.41.0 changed or added.

Desktop's executor dispatches a built-in only once it is ready.
"""

from __future__ import annotations

import json

from src.config.schema import ToolHost, ToolsConfig
from src.tools.executor import ToolExecutor
from tests.desktop_adapters.carry_4410 import ready


def _executor() -> ToolExecutor:
    return ready(ToolExecutor(
        config=ToolsConfig(hosts={"localhost": ToolHost(address="127.0.0.1")})
    ), "read_file", "apply_patch")


async def _read(executor: ToolExecutor, path, **kwargs):
    return await executor.execute(
        "read_file", {"host": "localhost", "path": str(path), **kwargs}
    )


_RAW_HEADER = "<<<ODIN_READ_FILE_RAW_V1 "
_RAW_SEPARATOR = ">>>\n<<<ODIN_READ_FILE_RAW_CONTENT_V1>>>\n"
_RAW_END = "<<<ODIN_READ_FILE_RAW_END_V1>>>"


def _split_raw(output: str) -> tuple[dict, bytes]:
    header, framed = output[len(_RAW_HEADER):].split(_RAW_SEPARATOR, 1)
    metadata = json.loads(header)
    encoded = framed.encode("utf-8")
    content_bytes = metadata["content_bytes"]
    content = encoded[:content_bytes]
    assert encoded[content_bytes:] == _RAW_END.encode("ascii")
    return metadata, content


def _after_a_banner(executor, banner="Authorized use only.\nActivity is monitored.\n"):
    """Without connection reuse, a login banner is part of every command's output (#916)."""
    run = executor.files_docs_tools._run_on_host

    async def run_on_host(host, command, **kwargs):
        output, code = await run(host, command, **kwargs)
        return banner + output, code

    executor.files_docs_tools._run_on_host = run_on_host
    return executor


async def test_raw_mode_reads_past_a_login_banner(tmp_path):
    target = tmp_path / "file.txt"
    target.write_bytes(b"one\n" + b"x" * 300 + b"\nthree")
    plain = await _read(_executor(), target, raw=True)
    assert plain.ok and _split_raw(plain.output)[1] == target.read_bytes()

    result = await _read(_after_a_banner(_executor()), target, raw=True)

    assert result.ok and result.output == plain.output


async def test_raw_mode_empty_range_and_oversize_line_read_past_a_login_banner(tmp_path):
    target = tmp_path / "file.txt"
    target.write_text("x" * 20_000 + "\n")

    empty = await _read(_after_a_banner(_executor()), target, raw=True, start_line=9)
    oversize = await _read(_after_a_banner(_executor()), target, raw=True)

    assert empty.ok and _split_raw(empty.output)[0]["content_bytes"] == 0
    assert oversize.ok is False
    assert oversize.output == (
        "Error: source line 1 exceeds the read_file output budget; no lines returned."
    )


async def test_a_patch_applied_behind_a_login_banner_is_reported_as_applied(tmp_path):
    """It was applied, and then reported as an invalid result envelope."""
    target = tmp_path / "file.txt"
    target.write_text("one\ntwo\n")

    async def patch(banner, old, new):
        return await _after_a_banner(_executor(), banner).execute("apply_patch", {
            "host": "localhost", "root": str(tmp_path), "patch_text": (
                f"*** Begin Patch\n*** Update File: file.txt\n@@\n-{old}\n+{new}\n"
                "*** End Patch"),
        })

    applied = await patch("Authorized use only.\n", "one", "1")
    unterminated = await patch("Authorized use only.", "two", "2")
    refused = await patch("Authorized use only.\n", "absent", "x")

    assert applied.output == unterminated.output == "Applied patch successfully:\n- file.txt"
    assert target.read_text() == "1\n2\n"
    assert not refused.ok
    assert "failed without changing the final file set" in refused.output
