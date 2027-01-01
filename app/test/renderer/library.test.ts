import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Conversation } from '../../src/shared/api'
import { library, libraryError, moveChat, putFolder, removeFolder, togglePin } from '../../src/renderer/src/library'
import { markPreviewsRead, state } from '../../src/renderer/src/store'

const old = (id: string, extra: Partial<Conversation> = {}): Conversation => ({ id, title: 'New chat',
  parent_id: null, rev: 5, unread: 0, archived: false, updated_at: new Date(Date.now() - 172800000).toISOString(), ...extra })
const ok = (result: unknown) => ({ ok: true, result })
const remove = vi.fn(async () => ok({ disposition: 'deleted' }))
const read = vi.fn(async ({ id }: { id: string }) => ok({ conversation: old(id, { rev: 6 }) }))
const write = vi.fn(async (_key: string, _value: string) => ok({}))
beforeEach(() => {
  vi.stubGlobal('window', { odin: {
    deleteConversation: remove, markRead: read, setViewPreference: write
  } })
  Object.assign(state, { activeId: 'open', loaded: true, views: {}, busy: {}, pending: [], conversations: [old('open')],
    app: { link: 'ready' }, recoveryEpoch: 0, recoveryError: undefined })
  Object.assign(library, { folders: [], membership: {}, pins: [] })
})
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks() })

describe('chat library', () => {
  it('pins, groups, and ungroups without modifying core ownership', async () => {
    state.conversations.push(old('normal'))
    putFolder({ name: 'Lab', id: 'lab', tint: 'Sage', expanded: false })
    for (const id of ['normal', 'open']) { togglePin(id); moveChat(id, 'lab') }
    expect(library.pins).toEqual([])
    expect(library.membership).toEqual({ normal: 'lab', open: 'lab' })
    expect(library.folders[0]?.expanded).toBe(true)
    togglePin('normal'); expect(library.pins).toEqual(['normal'])
    await removeFolder('lab'); expect(library.membership).toEqual({})
    expect(write).toHaveBeenLastCalledWith('library', JSON.stringify(library))
    expect(state.conversations).toHaveLength(2)
    expect(remove).not.toHaveBeenCalled()
  })
  it('restores the last confirmed folder and pin snapshot after rapid changes fail', async () => {
    const folder = { name: 'Lab', id: 'lab', tint: 'Sage' as const, expanded: false }
    expect(await putFolder({ ...folder, name: ' ' })).toBe(false)
    expect(await moveChat('open', 'missing')).toBe(false)
    expect(write).not.toHaveBeenCalled()
    write.mockResolvedValueOnce(ok({})).mockRejectedValueOnce(Error('private')).mockResolvedValueOnce({ ok: false, result: null })
    const created = putFolder(folder)
    const moved = moveChat('open', folder.id)
    const pinned = togglePin('open')
    expect(await Promise.all([created, moved, pinned])).toEqual([true, false, false])
    expect(library).toEqual({ folders: [folder], pins: [], membership: {} })
    expect(libraryError.value).toContain('Could not save your folders and pins to your profile')
    await moveChat('open', folder.id)
    await moveChat('open')
    expect(library.membership).toEqual({})
    expect(libraryError.value).toBe('')
  })
  it('marks through the shown message only, without selecting another chat', async () => {
    state.conversations.push(old('unread', { unread: 2 }))
    await markPreviewsRead([{ id: 'unread', through: 'shown' }])
    expect(read).toHaveBeenCalledExactlyOnceWith({ id: 'unread', through_message_id: 'shown' })
    expect(state.activeId).toBe('open')
  })
})
