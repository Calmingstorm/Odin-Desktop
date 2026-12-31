import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Conversation } from '../../src/shared/api'
import { collectTemporary } from '../../src/renderer/src/temporary'
import { library, moveChat, putFolder, removeFolder, setRetention, togglePin } from '../../src/renderer/src/library'
import { composer } from '../../src/renderer/src/stores/composer'
import { markPreviewsRead, state } from '../../src/renderer/src/store'

const old = (id: string, extra: Partial<Conversation> = {}): Conversation => ({ id, title: 'New chat', temporary: true,
  parent_id: null, rev: 5, unread: 0, archived: false, updated_at: new Date(Date.now() - 172800000).toISOString(), ...extra })
const ok = (result: unknown) => ({ ok: true, result })
const remove = vi.fn(async () => ok({ disposition: 'deleted' }))
const read = vi.fn(async ({ id }: { id: string }) => ok({ conversation: old(id, { temporary: false, rev: 6 }) }))
const snapshot = vi.fn(async ({ conversation_id }: { conversation_id: string }) => ok({
  conversation: state.conversations.find(c => c.id === conversation_id), running: null, queued: [],
  unresolved: conversation_id === 'unknown' ? [{}] : [], recent: conversation_id === 'paused' ? [{ outcome: 'suspended' }] : []
}))
const draft = vi.fn(async (id: string) => ok({ text: id === 'saved' ? 'Unsent' : '' }))
beforeEach(() => {
  vi.stubGlobal('window', { localStorage: { setItem: vi.fn() }, odin: {
    snapshotConversation: snapshot, getDraft: draft, deleteConversation: remove, markRead: read,
    workList: async () => ok({ items: [{ conversation_id: 'agent', kind: 'agent', state: 'running' }, { conversation_id: 'schedule', kind: 'schedule', state: 'paused' }] })
  } })
  Object.assign(state, { activeId: 'open', loaded: true, views: {}, busy: {}, pending: [], conversations: [old('open')],
    app: { link: 'ready' }, recoveryEpoch: 0, recoveryError: undefined })
  Object.assign(library, { folders: [], membership: {}, pins: [], retention: 1440 })
  composer.drafts = {}
})
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks() })

describe('chat library', () => {
  it('pins, groups, and ungroups without modifying core ownership or adopting temporary chats', () => {
    state.conversations.push(old('normal', { temporary: false }))
    putFolder({ name: 'Lab', id: 'lab', tint: 'Sage', expanded: false })
    for (const id of ['normal', 'open']) { togglePin(id); moveChat(id, 'lab') }
    expect(library.pins).toEqual([])
    expect(library.membership).toEqual({ normal: 'lab' })
    expect(library.folders[0]?.expanded).toBe(true)
    togglePin('normal'); expect(library.pins).toEqual(['normal'])
    removeFolder('lab'); expect(library.membership).toEqual({})
    expect(state.conversations).toHaveLength(2)
    expect(remove).not.toHaveBeenCalled()
  })
  it('expires only explicit idle temporary chats, after checking drafts, effects, and suspension', async () => {
    state.conversations.push(old('normal', { temporary: false }), old('legacy', { temporary: undefined }), old('recent', { updated_at: new Date().toISOString() }),
      ...['working','draft','saved','paused','unknown','agent','schedule','expired'].map(id => old(id)))
    state.busy.working = ['request']; composer.drafts.draft = 'unsent'
    await collectTemporary()
    expect(remove).toHaveBeenCalledExactlyOnceWith({ command_id: expect.any(String), id: 'expired', expected_rev: 5, temporary_only: true })
    expect(state.conversations.some(c => c.id === 'expired')).toBe(false)
    expect(snapshot).toHaveBeenCalledTimes(6)
  })
  it('never expires a kept or revisited conversation, even with its previous snapshot in flight', async () => {
    state.conversations.push(old('rescued'), old('visited'))
    draft.mockImplementationOnce(async () => { state.conversations[1] = old('rescued', { temporary: false, rev: 6 }); return ok({ text: '' }) })
    draft.mockImplementationOnce(async () => { state.activeId = 'visited'; return ok({ text: '' }) })
    await collectTemporary(); expect(remove).not.toHaveBeenCalled()
  })
  it('skips disconnected and disabled cleanup, and fails closed on draft read errors', async () => {
    state.conversations.push(old('candidate'))
    state.app.link = 'reconnecting'; await collectTemporary()
    state.app.link = 'ready'; setRetention(0); await collectTemporary(); expect(snapshot).not.toHaveBeenCalled()
    setRetention(1440); draft.mockResolvedValueOnce({ ok: false, result: null }); await collectTemporary()
    expect(remove).not.toHaveBeenCalled()
  })
  it('marks through the shown message only, without selecting another chat or reading Trash', async () => {
    state.conversations.push(old('unread', { unread: 2, temporary: false }), old('hidden', { unread: 1 }))
    await markPreviewsRead([{ id: 'unread', through: 'shown' }, { id: 'hidden', through: 'other' }])
    expect(read).toHaveBeenCalledExactlyOnceWith({ id: 'unread', through_message_id: 'shown' })
    expect(state.activeId).toBe('open')
  })
})
