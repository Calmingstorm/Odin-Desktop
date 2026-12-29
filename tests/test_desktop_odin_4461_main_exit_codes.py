"""Odin's blocked DNS exit case against Desktop's supervised entry point."""

import subprocess
import sys


def test_blocked_dns_worker_cannot_hold_process_exit():
    # Cancelling the asyncio caller does not stop a running libc lookup.
    proc = subprocess.run(
        [sys.executable, "-c", """
import asyncio, logging, threading
from src import __main__ as entry
from src.dns import run_dns

loop = asyncio.new_event_loop()
started = asyncio.Event()
def lookup():
    loop.call_soon_threadsafe(started.set)
    threading.Event().wait()

loop.create_task(run_dns(lookup))
loop.run_until_complete(started.wait())
entry._FINALIZE_STEP_TIMEOUT = 0.25
entry._finalize_and_exit(loop, entry.AdoptedZombieReaper(), logging.getLogger('test'), 0)
"""],
        capture_output=True, timeout=6,
    )
    assert proc.returncode == 1
    assert b"executor shutdown did not finish" in proc.stderr
