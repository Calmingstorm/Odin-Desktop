import type { ScheduleRow, ScheduleRun } from '../../shared/api'
import { scheduleTime } from './schedule-time'

/** Core holds the due slot (including a retry) until the callback settles. */
type ObservedSchedule = ScheduleRow & { run_started_at?: string | null }

export function scheduleEnded(row: ObservedSchedule): boolean {
  return Boolean((row.cron || row.one_time) && !row.trigger && !row.next_run && !row.retry_at &&
    !row.run_started_at && !row.paused && !row.inert_reason && !row.recovery_required)
}

/** A retry always takes priority, even over an earlier regular slot. */
export function scheduleNext(row: ObservedSchedule): string {
  if (row.paused || row.inert_reason || row.recovery_required) {
    if (row.retry_at) return `Suspended retry: ${scheduleTime(row.retry_at, row)}.`
    return row.next_run && !row.retry_at ? `Stored slot: ${scheduleTime(row.next_run, row)}.` : ''
  }
  if (row.run_started_at) {
    return row.cron && row.next_run ? `Run in progress. Regular slot: ${scheduleTime(row.next_run, row)}.` : 'Run in progress.'
  }
  if (row.retry_at) {
    const retry = `Next retry: ${scheduleTime(row.retry_at, row)}.`
    if (!row.cron || !row.next_run) return retry
    return Date.parse(row.next_run) > Date.parse(row.retry_at)
      ? `${retry} Regular slot: ${scheduleTime(row.next_run, row)}.`
      : `${retry} Regular runs wait for the retry.`
  }
  if (row.next_run) return `It runs next ${scheduleTime(row.next_run, row)}.`
  return scheduleEnded(row) ? 'No more scheduled runs.' : ''
}

/** Display the scheduler's observations without turning unknown effects into a successful run. */
export function scheduleRecovery(row: ScheduleRow): string[] {
  const lines: string[] = []
  if (row.recovery_required) lines.push(row.recovery_required)
  const missed = row.missed_run
  if (missed) {
    const count = `${missed.count_truncated ? 'at least ' : ''}${missed.missed_count}`
    lines.push(`Missed ${count} scheduled run${missed.missed_count === 1 ? '' : 's'}; due ${missed.due_at}.`)
    if (missed.policy === 'coalesced') lines.push(`Missed ${row.action === 'digest' ? 'digests' : 'reminders'} are coalesced into one catch-up notice, not one delivery per missed run.`)
    else lines.push('Missed actions are not replayed automatically. Run now is a separate explicit action.')
  }
  if (row.settlement) lines.push(`Last run settlement: ${row.settlement}.`)
  return lines
}

export function scheduleRunLabel(run: Pick<ScheduleRun, 'status'>): string {
  return run.status === 'success' ? 'Succeeded' : run.status === 'failure' ? 'Failed' : run.status === 'skipped' ? 'Not run' : 'Unknown'
}
