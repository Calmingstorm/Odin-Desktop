"""Check the child score without creating memory pressure."""
import sys
from pathlib import Path

import pytest

from src.tools.mcp.client import MCPServerConnection

FAKE = str(Path(__file__).parent / "fakes" / "mcp_stdio_server.py")

class TestChildEnv:
    @pytest.mark.skipif(sys.platform != "linux", reason="Linux OOM selection")
    async def test_oom_score_inside_stdio_server(self, tmp_path):
        score = Path("/proc/self/oom_score_adj")
        before = int(score.read_text())
        conn = MCPServerConnection(
            "score", "stdio", command=sys.executable,
            args=["-c", "import runpy, sys, pathlib; "
                  "pathlib.Path('score').write_bytes(pathlib.Path('/proc/self/oom_score_adj')"
                  ".read_bytes()); "
                  "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')",
                  FAKE, "legacy"], cwd=str(tmp_path),
        )
        await conn.connect()
        try:
            assert int(score.read_text()) == before
            assert int((tmp_path / "score").read_text()) == min(before + 500, 1000)
        finally:
            await conn.disconnect()
