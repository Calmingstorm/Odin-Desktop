import type { ActivityPage, Message } from '../../shared/api'
import type { SteerLine, ToolEntry } from './store'

export type ActivityItem = { kind: 'call'; call: ToolEntry } | { kind: 'update'; message: Message }
type Row =
  | { kind: 'message'; key: string; message: Message; index: number }
  | { kind: 'steer'; key: string; steer: SteerLine; live: boolean }
  | { kind: 'activity'; key: string; requestId: string; items: ActivityItem[]; entries: ToolEntry[] }
type Event = { seq: number } & (Exclude<Row, { kind: 'activity' }> | { kind: 'item'; key: string; requestId: string; item: ActivityItem })

/** A read-only merge. A settlement changes a row in place, never its position. Neither an
 * update nor a steer is a second prompt. Keep message ids intact for history and search. */
export function chatTimeline(messages: Message[], page: ActivityPage, runningId?: string, local: SteerLine[] = []): Row[] {
  const { activity, tools } = page
  const events: Event[] = []
  const legacyAnchor = new Map<string, number>()
  let seq = 0
  messages.forEach((message, index) => {
    seq = activity?.positions[message.id] ?? seq + 0.001
    const requestId = message.request_id
    if (requestId && message.role === 'assistant') legacyAnchor.set(requestId, seq - 0.0001)
    if (message.role === 'update') {
      events.push({ kind: 'item', key: `update:${message.id}`, seq, requestId: requestId ?? '', item: { kind: 'update', message } })
    } else events.push({ kind: 'message', key: message.id, seq, message, index })
  })
  for (const [requestId, entries] of Object.entries(tools ?? {})) {
    for (const call of entries) {
      events.push({ kind: 'item', key: `call:${requestId}:${call.invocation_id}`, requestId,
        seq: call.event_seq ?? legacyAnchor.get(requestId) ?? Infinity, item: { kind: 'call', call } })
    }
  }
  const pending = new Map(local.map((s) => [s.control_command_id, s]))
  for (const saved of activity?.steers ?? []) {
    const id = saved.control_command_id
    const current = pending.get(id)
    pending.delete(id)
    const status = saved.disposition === 'consumed' || saved.disposition === 'closed' ? saved.disposition : 'queued'
    events.push({ kind: 'steer', key: `steer:${id}`, seq: saved.event_seq, live: !!current,
      steer: { control_command_id: id, text: saved.text, sentAt: saved.created_at, status: current?.status ?? status, detail: current?.detail } })
  }
  // While admission is in flight, anchor the local line between the last seen event and the next.
  for (const steer of pending.values()) {
    if (!steer.text && ['closed', 'stale_binding'].includes(steer.status)) continue
    events.push({ kind: 'steer', key: `steer:${steer.control_command_id}`, seq: (steer.sentAfter ?? Infinity) + 0.5,
      live: !!runningId, steer })
  }
  const rows: Row[] = []
  for (const event of events.sort((a, b) => a.seq - b.seq)) {
    if (event.kind !== 'item') {
      rows.push(event)
      continue
    }
    let group = rows.at(-1)
    if (group?.kind !== 'activity' || group.requestId !== event.requestId) {
      group = { kind: 'activity', key: event.key, requestId: event.requestId, entries: [], items: [] }
      rows.push(group)
    }
    group.items.push(event.item)
    if (event.item.kind === 'call') group.entries.push(event.item.call)
  }
  return rows
}
