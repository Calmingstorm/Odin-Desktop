"""Keep a command OOM from stopping the launcher, core and every chat."""
import asyncio
import os
from pathlib import Path

from dbus_next import Message, Variant
from dbus_next.aio import MessageBus


async def protect_core() -> None:
    # An existing app scope's OOMPolicy is immutable. Ask the session manager
    # for a sibling scope for this core and its future children, not a wrapper
    # process: the app's parent pipe, PID, signals and wait status stay intact.
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return
    try:
        group = Path("/proc/self/cgroup").read_bytes().strip()
        if not group.startswith(b"0::/user.slice/") or not group.endswith((b".scope", b".service")):
            return
        parent, unit = group.rsplit(b"/", 1)
        if not parent.endswith(b"/app.slice") or not unit.startswith(
            (rb"app-odin\x2ddesktop-", rb"app-odin\x2ddesktop@", b"app-odin-desktop-",
             rb"app-gnome-odin\x2ddesktop-")
        ):
            return
        pid = os.getpid()
        async with asyncio.timeout(1):
            bus = MessageBus()
            try:
                await bus.connect()
                await bus.call(Message(
                    destination="org.freedesktop.systemd1", path="/org/freedesktop/systemd1",
                    interface="org.freedesktop.systemd1.Manager", member="StartTransientUnit",
                    signature="ssa(sv)a(sa(sv))",
                    body=[f"app-odin-core-{pid}.scope", "fail", [
                        ["Slice", Variant("s", "app.slice")],
                        ["OOMPolicy", Variant("s", "continue")],
                        ["PIDs", Variant("au", [pid])],
                    ], []],
                ))
            finally:
                bus.disconnect()
    except Exception:
        # A missing, old or unresponsive user manager cannot gate startup.
        pass
