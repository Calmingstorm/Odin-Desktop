import type { AgentCall, AgentLine, AgentThread, WorkItem } from '../../shared/api'
import { workStartedMillis } from './work-format'
import { isActive } from './stores/work'

export const metadata = (item: WorkItem): Record<string, unknown> => typeof item.detail === 'string' ? {} : item.detail
export const turnOf = (item: WorkItem): string => String(metadata(item).turn_id || item.request_id || '')

export function groupsFor(items: WorkItem[], current: string | null, turn: string) {
  const grouped = new Map<string, WorkItem[]>()
  for (const item of items) {
    if (item.kind !== 'agent' || (turn && turnOf(item) !== turn)) continue
    const key = item.conversation_id ?? ''
    const group = grouped.get(key) ?? []
    group.push(item)
    grouped.set(key, group)
  }
  const start = (item: WorkItem) => workStartedMillis(item.started_at)
  return Array.from(grouped, ([cid, agents]) => ({ cid,
    active: agents.some(isActive), latest: Math.max(...agents.map(start)),
    agents: agents.sort((a, b) => Number(isActive(b)) - Number(isActive(a)) || start(b) - start(a))
  })).sort((a, b) => Number(b.cid === current) - Number(a.cid === current) ||
    Number(b.active) - Number(a.active) || b.latest - a.latest)
}

export function elapsed(item: WorkItem, now: number): string {
  const start = workStartedMillis(item.started_at)
  const end = isActive(item) ? now : workStartedMillis(metadata(item).ended_at as WorkItem['started_at'])
  if (!start || !end) return ''
  const sec = Math.max(0, Math.floor((end - start) / 1000))
  if (sec >= 3600) return `${Math.floor(sec / 3600)}h ${Math.floor(sec / 60) % 60}m`
  return `${sec >= 60 ? Math.floor(sec / 60) + 'm ' : ''}${sec % 60}s`
}

export function uncertain(item: WorkItem): boolean {
  return item.settlement?.state === 'unknown' || ['interrupted', 'unknown'].includes(item.state) ||
    (!isActive(item) && ['unproven', 'unknown'].includes(String(item.settlement?.resource_release)))
}

export function status(item: WorkItem, now: number): string {
  if (uncertain(item)) return 'Needs attention'
  if (isActive(item)) return Number(metadata(item).retry_at) * 1000 > now ? 'Waiting' : item.state === 'stopping' ? 'Stopping' : 'Running'
  if (['completed', 'done'].includes(item.state)) return 'Finished'
  if (['killed', 'cancelled', 'stopped'].includes(item.state)) return 'Stopped'
  return 'Needs attention'
}

export function phase(item: WorkItem): string {
  const labels: Record<string, string> = { executing_tool: 'Using tools…', waiting_for_children: 'Waiting for other agents…', generating: 'Working on a reply…' }
  return labels[String(metadata(item).phase)] ?? 'Working…'
}

export function description(item: WorkItem): string {
  if (uncertain(item)) return 'The outcome is not confirmed.'
  const meta = metadata(item)
  const text = item.preview || meta.error || meta.result || meta.progress || (typeof item.detail === 'string' && item.detail)
  return typeof text === 'string' && text.trim() ? text : isActive(item) ? phase(item) : ''
}

type Group = { kind: 'calls'; calls: AgentCall[]; key: string } | { kind: 'line'; line: AgentLine; key: string }
export function blocks(thread: AgentThread | null): Group[] {
  const result: Group[] = []
  for (const [index, row] of (thread?.rows ?? []).entries()) {
    if (row.kind !== 'call') {
      result.push({ kind: 'line', key: `${row.kind}:${row.sequence ?? index}`, line: row })
      continue
    }
    const prior = result.at(-1)
    if (prior?.kind === 'calls') prior.calls.push(row)
    else result.push({ kind: 'calls', key: `call:${row.id}`, calls: [row] })
  }
  return result
}
