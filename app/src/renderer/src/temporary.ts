import { odin } from './bridge'
import { isBusy, state, deleteConversation } from './store'
import { library, intervals } from './library'
import { attachmentsFor, composer, isSending } from './stores/composer'
import { isActive } from './stores/work'
import type { Conversation } from '../../shared/api'

let sweeping = false
function eligible(c: Conversation, epoch: number): boolean {
  const minutes = library.retention
  return c.temporary === true && !c.archived && minutes > 0 && intervals.has(minutes) &&
    Date.now() - Date.parse(c.updated_at) >= minutes * 60_000 && state.activeId !== c.id &&
    state.recoveryEpoch === epoch && state.loaded && state.app.link === 'ready' && !state.recoveryError &&
    !isBusy(c.id) && !state.pending.some(p => p.conversation_id === c.id) && !isSending(c.id) &&
    !composer.drafts[c.id] && !attachmentsFor(c.id).length
}

/** Run only with an open, connected renderer. A failed read is never permission to delete. */
export async function collectTemporary(): Promise<void> {
  if (sweeping) return
  sweeping = true
  try {
    const epoch = state.recoveryEpoch
    for (const c of [...state.conversations]) {
      if (!eligible(c, epoch)) continue
      const snap = await odin.snapshotConversation({ conversation_id: c.id, limit: 1 })
      if (!snap.ok) continue
      const { conversation, running, queued, recent, unresolved } = snap.result
      if (conversation.id !== c.id || conversation.rev !== c.rev || !eligible(conversation, epoch) || running ||
          queued.length || unresolved.length || recent.at(-1)?.outcome === 'suspended') continue
      const draft = await odin.getDraft(c.id)
      if (!draft.ok || draft.result.text || !eligible(c, epoch)) continue
      // Background agents and schedules can outlive the foreground turn. Do not remove their destination.
      const work = await odin.workList()
      if (!work.ok || work.result.items.some(item => item.conversation_id === c.id &&
        (isActive(item) || (item.kind === 'schedule' && !['completed', 'cancelled', 'failed'].includes(item.state))))) continue
      if (!eligible(c, epoch)) continue
      // Recheck local identity and pass the same revision into the core's atomic temporary-only delete.
      if (state.conversations.find(item => item.id === c.id) === c) await deleteConversation(c.id, c.rev)
    }
  } finally { sweeping = false }
}
