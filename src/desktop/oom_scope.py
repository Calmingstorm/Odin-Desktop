"""Keep a command OOM from stopping the launcher, core and every chat."""
import asyncio
import os
from pathlib import Path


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
        # dbus-next connects synchronously in its constructor, outside the
        # reach of an asyncio deadline. Use a nonblocking Unix connection.
        from jeepney import DBusAddress, MessageType, Properties, new_method_call
        from jeepney.io.asyncio import open_dbus_router

        name = "org.freedesktop.systemd1"
        root = "/org/freedesktop/systemd1"
        kind = "Service" if unit.endswith(b".service") else "Scope"
        current = DBusAddress(root + "/unit/self", name, f"{name}.{kind}")
        # Startup goes on after a second; a late answer (a busy login) still counts.
        async with asyncio.timeout(15), open_dbus_router() as bus:
            # Read the caller's actual unit, not the manager's default. Keep
            # existing resource limits and lifecycle whenever it already survives.
            reply = await bus.send_and_get_reply(Properties(current).get("OOMPolicy"))
            if reply.header.message_type != MessageType.method_return or reply.body not in (
                (("s", "stop"),), (("s", "kill"),),
            ):
                return
            pid = os.getpid()
            await bus.send_and_get_reply(new_method_call(
                DBusAddress(root, name, name + ".Manager"), "StartTransientUnit",
                "ssa(sv)a(sa(sv))", (f"app-odin-core-{pid}.scope", "fail", [
                    ("Slice", ("s", "app.slice")),
                    ("OOMPolicy", ("s", "continue")),
                    ("PIDs", ("au", [pid])),
                ], []),
            ))
    except Exception:
        # A missing, old or unresponsive user manager cannot gate startup.
        pass
