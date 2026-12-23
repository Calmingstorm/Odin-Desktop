"""Odin 4.41.0's tests/test_campaign_remote_supervisor_proof.py:
the cases his 4.37.0 to 4.41.0 changed or added.
"""

import base64
import io
import json
from types import SimpleNamespace

from src.tools import process_manager as pm
from tests.fakes.embedded import embedded_globals


def test_embedded_supervisor_records_only_empty_process_group(monkeypatch):
    files = {}

    class File(io.BytesIO):
        def __init__(self, path, text):
            super().__init__(files.get(path, b""))
            self.path, self.text = path, text

        def write(self, value):
            return super().write(value.encode() if isinstance(value, str) else value)

        def close(self):
            files[self.path] = self.getvalue()
            super().close()

        def read(self, *args):
            value = super().read(*args)
            return value.decode() if self.text else value

    def open_file(path, mode="r", **kwargs):
        if path.startswith("/proc/"):
            raise FileNotFoundError
        return File(path, "b" not in mode)

    leader = SimpleNamespace(pid=101, returncode=0, poll=lambda: 0, wait=lambda **kwargs: 0)
    script_globals = embedded_globals(
        monkeypatch, open_file=open_file,
        sys={"argv": [
            "supervisor", "/fixture", "fixture", base64.b64encode(b"fixture").decode(), "1",
        ]},
        os={"umask": lambda mode: None, "setsid": lambda: None,
            "open": lambda *args: 9123, "close": lambda fd: None,
            "getpgid": lambda pid: 101, "getsid": lambda pid: 99,
            "replace": lambda source, dest: files.update({dest: files[source]}),
            "killpg": lambda *args: (_ for _ in ()).throw(ProcessLookupError())},
        signal={"signal": lambda *args: None},
        subprocess={"check_output": lambda *args, **kwargs: b"fixture-start",
                    "Popen": lambda *args, **kwargs: leader},
        threading={"Thread": lambda **kwargs: SimpleNamespace(
            start=lambda: None, join=lambda **kwargs: None,
        )},
    )
    exec(compile(pm._REMOTE_SUPERVISOR, "<supervisor-fixture>", "exec"), script_globals)
    record = json.loads(files["/fixture/exit.json"])
    assert record["group_empty"] is True
    # F5 settles the verified scope, not all descendants. The real escapee
    # test below prevents this scoped empty=True from becoming a lie.
    assert record["empty"] is True
    assert record["containment"] == "process_group_only"
    assert record["exit_code"] == 0
    # #856: the supervisor measures the run on its own monotonic clock.
    assert isinstance(record["duration"], float) and record["duration"] >= 0
