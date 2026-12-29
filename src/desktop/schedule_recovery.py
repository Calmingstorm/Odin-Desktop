"""D12 planning only. Execution remains in the retained Scheduler."""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError

from ..scheduler.scheduler import Scheduler, _cron_run_after


def recover_due(schedule: dict, now: datetime, *, grace_seconds: int = 60,
                count_limit: int = 128, startable_at: datetime | None = None) -> bool:
    """Consume missed effects; reminders coalesce into one bounded notice.

    Workflow catch-up execution is bounded at zero: D12 missed actions wait
    for explicit run. Slot counting is bounded even after years of downtime.
    ``startable_at`` is when a slot the running scheduler held back (its lane
    busy, or its own run going) could first start: its lateness counts from
    there, so a wait for its turn is never mistaken for downtime.
    """
    due_value = schedule.get("next_run")
    if not due_value or schedule.get("retry_at") or schedule.get("paused"):
        return False
    try:
        due = datetime.fromisoformat(due_value).astimezone(UTC)
    except (ValueError, TypeError):
        return False
    reference = due if startable_at is None else max(due, startable_at)
    if now - reference <= timedelta(seconds=grace_seconds):
        schedule.pop("missed_run", None)
        return False
    count, truncated = 1, False
    cron = schedule.get("cron")
    if cron:
        zone = ZoneInfo(schedule.get("timezone") or "UTC")
        cursor = due.astimezone(zone)
        try:
            while count < count_limit:
                cursor = _cron_run_after(cron, cursor)
                if cursor.astimezone(UTC) > now:
                    break
                count += 1
            else:
                truncated = _cron_run_after(cron, cursor).astimezone(UTC) <= now
        except CroniterBadDateError:
            pass  # The final date is a real missed slot, not a broken definition.
    coalesce = schedule.get("action") in Scheduler.REPLAY_SAFE_ONE_TIME_ACTIONS
    schedule["missed_run"] = {
        "due_at": due.isoformat(), "observed_at": now.isoformat(),
        "lateness_seconds": int((now - due).total_seconds()),
        "missed_count": count, "omitted_count": max(0, count - 1),
        "count_truncated": truncated,
        "policy": "coalesced" if coalesce else "manual",
        "workflow_catchup_limit": 0,
    }
    if coalesce:
        return False
    schedule["recovery_required"] = "Missed action; run explicitly. No effects were replayed."
    if cron:
        try:
            following = _cron_run_after(cron, now.astimezone(zone))
        except CroniterBadDateError:
            schedule.pop("next_run", None)
        else:
            schedule["next_run"] = following.astimezone(UTC).isoformat()
    else:
        schedule.pop("next_run", None)
    return True
