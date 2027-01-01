import { reactive, shallowReactive, watch } from 'vue'
import type { SideChatParams, SideChatState, SideThread } from '../../../shared/api'
import { odin } from '../bridge'
import { canAct, onCoreEvent, state } from '../store'
import { work } from './work'

export const MAX_SIDE_TEXT = 16000
export const MAX_THREADS = 8

export interface Report {
  text: string
  target: string
  sending: boolean
  editing: boolean
  resolved: 'submitted' | 'dismissed' | ''
  error: string
}

// Only the engine owns history. Keep selections and unsent edits across Work
// mounts and conversation changes, never in the main draft or conversation list.
function createSession(cid: string) {
  return reactive({
    cid, snapshot: null as SideChatState | null, selected: null as string | null,
    drafts: new Map<string, string>(), reports: new Map<string, Report>(),
    overview: false, targets: new Map<string, string>(), error: '', readError: '',
    serial: 0, pending: null as SideChatParams['action'] | null
  })
}
export type SideSession = ReturnType<typeof createSession>
const sessions = shallowReactive(new Map<string, SideSession>())
export function sessionFor(cid: string): SideSession {
  let session = sessions.get(cid)
  if (!session) { session = createSession(cid); sessions.set(cid, session) }
  return session
}

watch(() => state.app.coreInstanceId, (id, previous) => {
  if (previous !== id) sessions.clear()
}, { flush: 'sync' })
watch(() => state.recoveryEpoch, () => {
  for (const session of sessions.values()) {
    session.serial++
    session.pending = null
    session.snapshot = null
  }
}, { flush: 'sync' })
onCoreEvent(event => {
  if (event.type === 'conversation.deleted' || event.type === 'conversation.context_reset') {
    sessions.delete(String(event.payload.conversation_id))
  }
})

export function activeSession(session: SideSession): boolean {
  return sessions.get(session.cid) === session && state.activeId === session.cid && canAct(session.cid)
}

// A steer must never silently become a normal send or land on a later task.
export function reportTarget(cid: string): string {
  const task = state.views[cid]?.running
  return JSON.stringify([cid, state.recoveryEpoch, task?.request_id, task?.generation])
}

export function chooseSide(session: SideSession, id: string): void {
  session.overview = false
  session.selected = id
  session.error = ''
}

// A mutation supersedes an outstanding poll. No poll or second mutation may
// race its acknowledgement, which is itself a complete conversation snapshot.
export async function requestSide(session: SideSession, action: SideChatParams['action'], thread?: SideThread, text?: string): Promise<boolean> {
  if (!activeSession(session) || (session.pending && session.pending !== 'list')) return false
  if (thread && !session.snapshot?.threads.includes(thread)) return false
  if (action === 'ask' && (!text?.trim() || text.trim().length > MAX_SIDE_TEXT)) {
    session.error = 'Use 1–16,000 characters for a side question.'
    return false
  }
  const serial = ++session.serial
  const current = () => sessions.get(session.cid) === session && session.serial === serial
  const selected = session.selected
  const target = reportTarget(session.cid)
  session.pending = action
  const error = action === 'list' ? 'readError' : 'error'
  session[error] = ''
  try {
    const reply = await odin.sideChat({ conversation_id: session.cid, action,
      ...(thread ? { id: thread.id, revision: thread.revision } : {}), ...(text ? { text: text.trim() } : {}) })
    if (!current()) return false
    if (!reply.ok) { session[error] = reply.error.message; return false }
    session.readError = ''
    session.snapshot = reply.result
    const threads = session.snapshot.threads
    if (action === 'ask' && threads[0]) session.targets.set(thread?.id ?? threads[0].id, target)
    if (action === 'dismiss' && thread) {
      session.drafts.delete(thread.id)
      session.targets.delete(thread.id)
      for (const m of thread.messages) session.reports.delete(m.id)
      if (session.selected === thread.id) session.overview = threads.length > 0
    }
    for (const item of threads) {
      const last = item.messages.at(-1)
      if (!item.running && last?.role === 'assistant' && last.draft_to_main && !session.reports.has(last.id)) {
        // Bind to the task at question time, not whatever is active when a
        // delayed answer is read. An unknown binding requires explicit review.
        session.reports.set(last.id, { text: last.text, target: session.targets.get(item.id) ?? '',
          sending: false, editing: false, resolved: '', error: '' })
      }
      if (!item.running) session.targets.delete(item.id)
    }
    if (session.selected === null || (session.selected && !threads.some(item => item.id === session.selected)) ||
        (action === 'ask' && !thread && session.selected === selected)) session.selected = threads[0]?.id ?? ''
    return true
  } catch {
    if (current()) session[error] = 'Could not reach Side chats. Check the conversation before retrying.'
    return false
  } finally {
    if (current()) session.pending = null
  }
}

export async function openSideChats(question: string): Promise<boolean> {
  const cid = state.activeId
  work.turn = work.selected = ''
  work.tab = 'side'
  work.open = true
  if (!cid || !canAct(cid)) return false
  const session = sessionFor(cid)
  if (!question) { chooseSide(session, ''); return true }
  if (session.pending && session.pending !== 'list') {
    state.notice = 'A side chat action is still pending. Your question is in the composer.'
    return false
  }
  // The bridge enforces context readiness atomically with ask. A refusal
  // keeps the entire slash command in its original draft via runBoxCommand.
  session.overview = false
  const accepted = await requestSide(session, 'ask', undefined, question)
  // On first open the mount read yields to admission. A refusal still needs
  // the current availability and any existing threads, not a blank panel.
  if (!accepted && !session.snapshot && !session.pending && activeSession(session)) void requestSide(session, 'list')
  return accepted
}
