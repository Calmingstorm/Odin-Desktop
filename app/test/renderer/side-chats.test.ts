import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SideChatParams, SideChatState, SideThread } from '../../src/shared/api'
import { flush, mount, type Mounted } from './component-host'

vi.mock('../../src/renderer/src/markdown', () => ({ renderMarkdown: (text: string) => text }))

let view: Mounted
let store: typeof import('../../src/renderer/src/store')
let composer: typeof import('../../src/renderer/src/stores/composer')
let work: typeof import('../../src/renderer/src/stores/work').work
const created_at = '2026-10-04T00:00:00Z'
const thread = (changes: Partial<SideThread> = {}): SideThread => ({
  id: 'one', title: 'First', revision: 3, running: false, error: null,
  messages: [{ id: 'q', created_at, role: 'user', text: 'Question', usage: null },
    { id: 'a', created_at, role: 'assistant', text: 'Answer', usage: { input: 45, cached: 30, output: 0 } }], ...changes
})
const ok = (...threads: SideThread[]) => ({ ok: true as const, result: { available: true, threads } as SideChatState })
const sideChat = vi.fn(async (_params: SideChatParams) => ok(thread()))
const submit = vi.fn(async () => ({ ok: true, result: { disposition: 'accepted' } }))
const steer = vi.fn(async () => ({ ok: true, result: { disposition: 'queued' } }))
const createConversation = vi.fn()
beforeEach(async () => {
  vi.resetModules(); vi.useFakeTimers(); vi.clearAllMocks(); sideChat.mockReset()
  vi.stubGlobal('window', { addEventListener() {}, odin: {
    getDraft: async () => ({ ok: true, result: { text: '' } }), setDraft: vi.fn(),
    workList: async () => ({ ok: true, result: { items: [] } }), sideChat, submit, steer, createConversation
  } })
  vi.stubGlobal('document', { activeElement: null, body: {}, addEventListener() {}, querySelector: vi.fn() })
  store = await import('../../src/renderer/src/store')
  composer = await import('../../src/renderer/src/stores/composer')
  work = (await import('../../src/renderer/src/stores/work')).work
  const { state } = store
  Object.assign(state.app, { link: 'ready', coreInstanceId: 'engine' })
  state.activeId = 'c1'
  for (const id of ['c1', 'c2']) {
    state.views[id] = { status: 'ready', hasData: true, epoch: 0, loadEpoch: 0, watermark: 0, loadToken: 0, held: [], messages: [], hasMore: false,
      loadingOlder: false, running: { request_id: 'task', generation: 1, started_at: '2026-10-04T00:00:00Z' }, queued: [], recent: [], unresolved: [], controls: {}, tools: {} }
  }
})
afterEach(() => { view?.unmount(); vi.useRealTimers(); vi.unstubAllGlobals() })
async function panel() {
  view = mount((await import('../../src/renderer/src/components/WorkPanel.vue')).default)
  await flush()
  if (work.tab !== 'side') { await view.root.button('Side chats').fire('click'); await flush() }
}
const field = (name: string) => view.root.findAll(node => node.tag === 'textarea' && node.props['aria-label'] === name)[0]!
async function click(label: string) { await view.root.button(label).fire('click'); await flush() }
async function icon(label: string) { await view.root.named(label).fire('click'); await flush() }
const sideField = () => field('Side message')
async function askForDraft() {
  sideField().type('Tell main about that'); await flush()
  sideChat.mockResolvedValueOnce(ok(thread({ running: true, revision: 4 })))
  await icon('Send side message')
  expect(sideChat).toHaveBeenLastCalledWith({ conversation_id: 'c1', action: 'ask', id: 'one', revision: 3, text: 'Tell main about that' })
  const messages = [...thread().messages, { id: 'draft', created_at, role: 'assistant' as const, text: 'Short version', usage: null, draft_to_main: true }]
  sideChat.mockResolvedValueOnce(ok(thread({ messages, revision: 5 })))
  await vi.advanceTimersByTimeAsync(1000); await flush()
  expect(steer).not.toHaveBeenCalled(); expect(submit).not.toHaveBeenCalled()
}
async function enter(text: string) {
  field('Message').type(text); await flush()
  field('Message').fire('keydown', { key: 'Enter', ctrlKey: true, preventDefault() {} }); await flush()
}

describe('Composer /btw routing', () => {
  it('submits the entire question on plain Enter exactly once on an idle, reopened conversation', async () => {
    store.state.views.c1!.running = null
    view = mount((await import('../../src/renderer/src/components/Composer.vue')).default); await flush()
    const text = 'here is my question'
    const question = { ...thread().messages[0]!, text }
    let accept!: () => void
    sideChat.mockImplementationOnce(() => new Promise(resolve => {
      accept = () => resolve(ok(thread({ messages: [question], running: true })))
    }))
    field('Message').type(`/btw ${text}`); await flush()
    field('Message').fire('keydown', { key: 'Enter', preventDefault() {} }); await flush()
    expect(work).toMatchObject({ open: true, tab: 'side' })
    const workView = mount((await import('../../src/renderer/src/components/WorkPanel.vue')).default)
    try {
      await flush()
      expect(composer.box.text).toBe(`/btw ${text}`)
      accept(); await flush()
      expect(sideChat).toHaveBeenCalledExactlyOnceWith({ action: 'ask', conversation_id: 'c1', text })
      expect(workView.root.findAll(n => n.props.class === 'body md').map(n => n.props.innerHTML)).toEqual([text])
      expect(composer.box.text).toBe('')
      for (const fn of [createConversation, submit, steer]) expect(fn).not.toHaveBeenCalled()
    } finally { workView.unmount() }
  })

  it('intercepts even pasted multiline questions on Home without consuming the draft or creating a parent', async () => {
    Object.assign(store.state, { activeId: null, homeDraft: { key: 'local:home:1', temporary: false }, listEpoch: 0, loaded: true })
    view = mount((await import('../../src/renderer/src/components/Composer.vue')).default); await flush()
    await enter('  /BTW one\ntwo')
    expect(work).toMatchObject({ open: true, tab: 'side' })
    expect(composer.box.text).toBe('  /BTW one\ntwo')
    for (const fn of [createConversation, submit, steer, sideChat]) expect(fn).not.toHaveBeenCalled()
  })

  it('opens on /btw alone, preserves attachments, declined questions and edits during admission', async () => {
    view = mount((await import('../../src/renderer/src/components/Composer.vue')).default); await flush()
    Object.assign(composer.composer.attachments, { c1: [{ id: 'file', name: 'draft.txt', size: 12, status: 'ready', ref: 'ref' }] })
    await enter('/btw')
    expect(work).toMatchObject({ open: true, tab: 'side' }); expect(sideChat).not.toHaveBeenCalled()
    expect(composer.box.text).toBe('')
    sideChat.mockRejectedValueOnce(new Error('offline'))
    await enter('/btw Keep')
    expect(composer.box.text).toBe('/btw Keep')
    let release!: () => void
    sideChat.mockImplementationOnce(() => new Promise(resolve => { release = () => resolve(ok(thread())) }))
    await enter('/btw first\nsecond')
    expect(sideChat).toHaveBeenLastCalledWith({ action: 'ask', conversation_id: 'c1', text: 'first\nsecond' })
    field('Message').type('replacement'); release(); await flush()
    expect(composer.box.text).toBe('replacement'); expect(composer.attachmentsFor('c1')).toHaveLength(1)
    expect(submit).not.toHaveBeenCalled(); expect(steer).not.toHaveBeenCalled()
  })
})

describe('Work side chats', () => {
  it('does not make a pinned thread follow a changed model just because a new branch is available', async () => {
    sideChat.mockResolvedValueOnce(ok(thread({ available: false })))
    await panel(); sideField().type('Keep this draft'); await flush()
    expect(view.root.textContent()).toContain('The model changed')
    expect(view.root.named('Send side message').props.disabled).toBe(true)
    await icon('New side chat'); sideField().type('Fresh question'); await flush()
    expect(view.root.named('Send side message').props.disabled).toBe(false)
  })

  it('keeps a draft while the parent has no context, then asks without a thread id', async () => {
    sideChat.mockResolvedValueOnce({ ok: true, result: { available: false, threads: [] } })
    store.state.views.c1!.running = null
    await panel(); sideField().type('Kept'); await flush()
    expect(view.root.textContent()).toContain('No main messages are available yet')
    expect(view.root.named('Send side message').props.disabled).toBe(true)
    await icon('Send side message'); expect(sideChat).toHaveBeenCalledTimes(1)
    view.unmount(); sideChat.mockResolvedValueOnce(ok()); await panel()
    expect(sideField().value).toBe('Kept')
    sideField().type('a'.repeat(16001)); await flush(); expect(view.root.named('Send side message').props.disabled).toBe(true)
    sideField().type('New'); await flush(); await icon('Send side message')
    expect(sideChat).toHaveBeenLastCalledWith({ conversation_id: 'c1', action: 'ask', text: 'New' })
    expect(sideField().value).toBe(''); expect(submit).not.toHaveBeenCalled()
  })

  it('renders standard messages, no management noise, polls and stops just this thread', async () => {
    await panel()
    expect(view.root.find('select')).toBeUndefined()
    expect(view.root.textContent()).not.toMatch(/cached|refresh|summarize|send to main|tokens|thread from here/i)
    expect(view.root.findAll(n => n.tag === 'article').map(n => n.props.class)).toEqual(['msg user', 'msg assistant'])
    expect(sideChat).toHaveBeenCalledExactlyOnceWith({ action: 'list', conversation_id: 'c1' })
    const target = { conversation_id: 'c1', id: 'one', revision: 3 }
    sideField().type('More'); await flush()
    sideChat.mockResolvedValueOnce(ok(thread({ revision: 4, running: true })))
    await icon('Send side message')
    expect(sideChat).toHaveBeenLastCalledWith({ ...target, action: 'ask', text: 'More' })
    expect(sideField().value).toBe('')
    sideChat.mockResolvedValueOnce(ok(thread({ revision: 5, running: true })))
    await vi.advanceTimersByTimeAsync(1000); await flush()
    expect(sideChat).toHaveBeenLastCalledWith({ action: 'list', conversation_id: 'c1' })
    sideChat.mockResolvedValueOnce(ok(thread({ error: 'Stopped.' })))
    await icon('Stop side reply')
    expect(sideChat).toHaveBeenLastCalledWith({ ...target, revision: 5, action: 'stop' })
    expect(view.root.textContent()).toContain('Stopped')
    sideChat.mockResolvedValueOnce(ok()); await icon('Back to side chats'); await icon('Delete side chat: First'); await click('Delete')
    expect(sideChat).toHaveBeenLastCalledWith({ ...target, action: 'dismiss' })
    await vi.advanceTimersByTimeAsync(2000); expect(sideChat).toHaveBeenCalledTimes(5)
  })

  it('separates threads, conversations and engine lifetimes, and ignores a late list', async () => {
    sideChat.mockResolvedValueOnce(ok(thread(), thread({ id: 'two', title: 'Second' })))
    await panel(); sideField().type('one draft'); await flush()
    await icon('Back to side chats'); await icon('Open side chat: Second'); sideField().type('two draft')
    await icon('Back to side chats'); await icon('Open side chat: First'); expect(sideField().value).toBe('one draft')
    let late!: () => void
    sideChat.mockImplementationOnce(() => new Promise(resolve => { late = () => resolve(ok(thread({ title: 'obsolete', error: 'old error' }))) }))
    store.state.views.c1!.running = null; await flush()
    store.state.activeId = 'c2'; await flush(); expect(sideField().value).toBe('')
    sideField().type('other conversation'); store.state.activeId = 'c1'; await flush(); late(); await flush()
    expect(sideField().value).toBe('one draft'); expect(view.root.textContent()).not.toContain('old error')
    store.state.app.coreInstanceId = 'new engine'; await flush(); expect(sideField().value).toBe('')
  })

  it('requires an explicit, target-bound report and never consumes the main box', async () => {
    await panel(); Object.assign(composer.box, { text: 'main draft', owner: 'c1' })
    await askForDraft(); await click('Edit'); expect(field('Message to main').value).toBe('Short version')
    field('Message to main').type('Edited answer'); await flush()
    store.state.views.c1!.running!.generation++; await flush()
    expect(view.root.button('Steer main').props.disabled).toBe(true)
    await click('Steer main'); expect(steer).not.toHaveBeenCalled()
    await click('Use current target'); await click('Steer main')
    expect(steer).toHaveBeenCalledWith(expect.objectContaining({ conversation_id: 'c1', request_id: 'task', generation: 2, text: 'Edited answer' }))
    expect(composer.box.text).toBe('main draft'); expect(submit).not.toHaveBeenCalled()
  })

  it('queues only the proposed text once, without an extra model command', async () => {
    await panel(); await askForDraft(); await click('Queue')
    expect(submit).toHaveBeenCalledWith(expect.objectContaining({ conversation_id: 'c1', text: 'Short version' }))
    expect(view.root.textContent()).toContain('Submitted to main')
    expect(sideChat.mock.calls.map(([p]) => p.action)).toEqual(['list', 'ask', 'list'])
    expect(steer).not.toHaveBeenCalled()
  })

  it('does not resurface a discarded proposal when navigating away and back', async () => {
    await panel(); await askForDraft(); await icon('Discard draft')
    await icon('Back to side chats'); await icon('Open side chat: First')
    expect(view.root.textContent()).not.toContain('Steer main')
    expect(steer).not.toHaveBeenCalled(); expect(submit).not.toHaveBeenCalled()
  })
})
