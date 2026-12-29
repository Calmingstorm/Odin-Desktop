"""Use Odin's Windows governor on this computer as well as on Windows PCs over SSH."""

from __future__ import annotations

from ...tools.windows_host.windows_safety import check_for_windows


def govern_command(
    self, command: str, host: str | None = None, *, kind: str = "command"
) -> tuple[bool, str, str]:
    """The local shell is PowerShell regardless of the OS in this computer's host entry."""
    from ...tools.executor import ToolExecutor, _host_lease_ctx
    from ...tools.ssh import is_local_address

    governor = getattr(self, "command_governor", None)
    if not governor:
        return True, "", ""
    active = _host_lease_ctx.get()
    target = (active.target if active is not None
              and host in {active.target.alias, active.target.address} else None)
    if target is None and host is not None:
        registry = getattr(self, "host_registry", None)
        target = registry.get(host, targetable_only=True) if registry is not None else None
    if not is_local_address(target.address if target is not None else host or ""):
        routed = ToolExecutor._govern_command
        original = getattr(routed, "linux_original", routed)
        return original(self, command, host, kind=kind)

    manager = getattr(self, "_permission_manager", None)
    check = check_for_windows(
        governor, kind, command,
        user_tier="admin" if manager is not None and manager.is_owner(
            self._current_user_id
        ) else None,
        host=host,
    )
    if not check.allowed:
        return False, check.denial_message(), ""
    note = ""
    if check.risk.value in ("high", "critical"):
        note = f"[governor: allowed — {check.risk.value} risk, {check.reason}]\n"
    return True, "", note
