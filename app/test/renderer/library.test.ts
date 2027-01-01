import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Conversation } from '../../src/shared/api'
import { library, moveChat, putFolder, removeFolder, togglePin } from '../../src/renderer/src/library'
import { markPreviewsRead, state } from '../../src/renderer/src/store'

const old = (id: string, extra: Partial<Conversation> = {}): Conversation => ({ id, title: 'New chat',
  parent_id: null, rev: 5, unread: 0, archived: false, updated_at: new Date(Date.now() - 172800000).toISOString(), ...extra })
const ok = (result: unknown) => ({ ok: true, result })
const remove = vi.fn(async () => ok({ disposition: 'deleted' }))
const read = vi.fn(async ({ id }: { id: string }) => ok({ conversation: old(id, { rev: 6 }) }))
beforeEach(() => {
  vi.stubGlobal('window', { localStorage: { setItem: vi.fn() }, odin: {
    deleteConversation: remove, markRead: read
  } })
  Object.assign(state, { activeId: 'open', loaded: true, views: {}, busy: {}, pending: [], conversations: [old('open')],
    app: { link: 'ready' }, recoveryEpoch: 0, recoveryError: undefined })
  Object.assign(library, { folders: [], membership: {}, pins: [] })
})
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks() })

describe('chat library', () => {
  it('pins, groups, and ungroups without modifying core ownership', () => {
    state.conversations.push(old('normal'))
    putFolder({ name: 'Lab', id: 'lab', tint: 'Sage', expanded: false })
    for (const id of ['normal', 'open']) { togglePin(id); moveChat(id, 'lab') }
    expect(library.pins).toEqual([])
    expect(library.membership).toEqual({ normal: 'lab', open: 'lab' })
    expect(library.folders[0]?.expanded).toBe(true)
    togglePin('normal'); expect(library.pins).toEqual(['normal'])
    removeFolder('lab'); expect(library.membership).toEqual({})
    expect(state.conversations).toHaveLength(2)
    expect(remove).not.toHaveBeenCalled()
  })
  it('marks through the shown message only, without selecting another chat', async () => {
    state.conversations.push(old('unread', { unread: 2 }))
    await markPreviewsRead([{ id: 'unread', through: 'shown' }])
    expect(read).toHaveBeenCalledExactlyOnceWith({ id: 'unread', through_message_id: 'shown' })
    expect(state.activeId).toBe('open')
  })
})
