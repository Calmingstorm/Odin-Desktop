import { beforeEach, afterEach, describe, it, expect, vi } from 'vitest'
import { mount, flush, type Mounted } from './component-host'

const ok = (result: unknown) => ({ ok: true, result })
const chat = (id: string) => ({ id, title: 'New chat', unread: 0, rev: 1, archived: false, parent_id: null, updated_at: '2026-10-04T00:00:00Z' })
function fixture() {
  return {
    getAppState: async () => ({ link: 'ready', coreInstanceId: 'core', noTray: false, unreceipted: 0 }),
    getSettings: async () => ok({ autostart: false }),
    onAppState: vi.fn(), onOpenConversation: vi.fn(), onEvent: vi.fn(), onReset: vi.fn(), onReceipt: vi.fn(),
    listConversations: vi.fn(async () => ok({ items: [], watermark: '1' })),
    getDraft: vi.fn(async () => ok({ text: '' })), setDraft: vi.fn(async () => ok({})),
    createConversation: vi.fn(async () => ok({ conversation: chat('created') })),
    snapshotConversation: vi.fn(async ({ conversation_id }: { conversation_id: string }) => ok({
      conversation: chat(conversation_id), watermark: '2', messages: { has_more: false, items: [] },
      queued: [], running: null, recent: [], unresolved: [], tools: {}, controls: [] })),
    submit: vi.fn(async () => ok({ disposition: 'accepted' })), stop: vi.fn(async () => ok({ disposition: 'requested' }))
  }
}
let api: ReturnType<typeof fixture>
let store: typeof import('../../src/renderer/src/store')
let component: Mounted | undefined
beforeEach(async () => {
  vi.resetModules()
  vi.useFakeTimers()
  api = fixture()
  vi.stubGlobal('window', { odin: api, addEventListener: vi.fn() })
  vi.stubGlobal('document', { activeElement: null, addEventListener: vi.fn(), hasFocus: () => false, visibilityState: 'hidden' })
  store = await import('../../src/renderer/src/store')
  await store.init()
  component = mount((await import('../../src/renderer/src/components/Composer.vue')).default)
  await flush()
})
afterEach(() => { component?.unmount(); component = undefined; vi.useRealTimers(); vi.unstubAllGlobals() })
const send = () => component!.root.find('form')!.fire('submit', { preventDefault: vi.fn() })

describe('Home has no persistent chat until first send', () => {
  it('shows new answers on Home without reading them, and opens the chosen preview', async () => {
    const news = { ...chat('news'), title: 'Research notes', unread: 2 }
    store.state.conversations = [news, { ...news, id: 'old', title: 'Archived', archived: true }, chat('quiet')]
    const markRead = vi.fn()
    Object.assign(api, { markRead })
    api.snapshotConversation.mockResolvedValueOnce(ok({ conversation: news, recent: [], unresolved: [], queued: [],
      running: null, messages: { items: [{ id: 'reply', role: 'assistant', text: 'I found it.' }] } }))
    const away = mount((await import('../../src/renderer/src/components/AwayList.vue')).default)
    try {
      await flush()
      expect(away.root.textContent()).toContain('While you were away')
      expect(away.root.textContent()).toContain('I found it.')
      expect(away.root.textContent()).not.toContain('Archived')
      expect(api.snapshotConversation).toHaveBeenCalledExactlyOnceWith({ conversation_id: 'news', limit: 3 })
      expect(markRead).not.toHaveBeenCalled()
      await away.root.findAll(n => n.props.class === 'away-item')[0]!.fire('click')
      expect(store.state.activeId).toBe('news')
    } finally { away.unmount() }
  })

  it('opens a folder and starts a chat there without splitting or losing the draft', async () => {
    Object.assign(api, { setViewPreference: vi.fn(async () => ok(null)) })
    const { library } = await import('../../src/renderer/src/library')
    library.folders.push({ id: 'f', name: 'Notes', tint: 'Sage', expanded: false })
    const list = mount((await import('../../src/renderer/src/components/ConversationList.vue')).default)
    try {
      component!.root.find('textarea')!.type('Keep this text')
      await list.root.named('Notes').fire('click'); await flush()
      await list.root.button('New chat here').fire('click'); await flush()
      expect(component!.root.find('textarea')!.value).toBe('Keep this text')
      await send(); await flush()
      expect(library.membership.created).toBe('f')
      expect(api.submit).toHaveBeenCalledWith(expect.objectContaining({ text: 'Keep this text' }))
    } finally { list.unmount() }
  })

  it('shares the active assistant across the sidebar and Home, separately from the owner', async () => {
    const { activePersonality } = await import('../../src/renderer/src/assistant-name')
    const { displayProfile, pictureFailed } = await import('../../src/renderer/src/stores/display-profile')
    const { default: Sidebar } = await import('../../src/renderer/src/components/Sidebar.vue')
    const { default: WelcomeMark } = await import('../../src/renderer/src/components/WelcomeMark.vue')
    const sidebar = mount(Sidebar), home = mount(WelcomeMark)
    try {
      const fallback = home.root.find('img')!.props.src
      activePersonality.value = { preset: 'custom', custom_name: 'Freya, the wise', presets: {} } as NonNullable<typeof activePersonality.value>
      displayProfile.name = 'Owner'
      displayProfile.personalities.set('custom', 'data:image/png;base64,AAAA')
      await flush()
      expect(sidebar.root.find('aside')?.props['aria-label']).toBe('Freya')
      expect(sidebar.root.textContent()).toContain('Owner')
      expect(home.root.find('img')!.props.src).toBe('data:image/png;base64,AAAA')
      expect(sidebar.root.find('img')!.props.src).toBe(home.root.find('img')!.props.src)
      pictureFailed('data:image/png;base64,AAAA'); await flush()
      expect(home.root.find('img')!.props.src).toBe(fallback)
      expect(sidebar.root.find('img')!.props.src).toBe(fallback)
    } finally { sidebar.unmount(); home.unmount() }
  })
  it('creates nothing on startup, navigation or typing, then sends once to a confirmed snapshot', async () => {
    expect(store.homeReady()).toBe(true)
    component!.root.find('textarea')!.type('check the server')
    await store.newConversation(); await store.newConversation(); await flush()
    await vi.advanceTimersByTimeAsync(500)
    expect(store.state.activeId).toBeNull()
    expect(api.getDraft).toHaveBeenCalledWith('local:home:new')
    expect(api.setDraft).toHaveBeenCalledWith('local:home:new', 'check the server')
    expect(api.createConversation).not.toHaveBeenCalled()
    expect(api.snapshotConversation).not.toHaveBeenCalled()
    const first = send(); send(); await first; await flush()
    expect(api.createConversation).toHaveBeenCalledOnce()
    expect(api.submit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ text: 'check the server', conversation_id: 'created' }))
    expect(store.state.activeId).toBe('created')
  })
  it('restores one first message after restart and sends it in the last folder chosen', async () => {
    const drafts = new Map<string, string>()
    Object.assign(api, {
      getDraft: async (id: string) => ok({ text: drafts.get(id) ?? '' }),
      setDraft: async (id: string, text: string) => { drafts.set(id, text); return ok({ saved: true }) }
    })
    const restart = async () => {
      component!.unmount()
      vi.resetModules()
      store = await import('../../src/renderer/src/store')
      await store.init()
      component = mount((await import('../../src/renderer/src/components/Composer.vue')).default)
      await flush()
    }
    const first = vi.fn(), last = vi.fn()
    await store.newConversation('first', first); await flush()
    component!.root.find('textarea')!.type('Remember this')
    await vi.advanceTimersByTimeAsync(500)
    // Quit hands off to the main process immediately, before another typing pause.
    component!.root.find('textarea')!.type('Remember this too')
    await restart()
    expect(component!.root.find('textarea')!.value).toBe('Remember this too')
    await store.newConversation('first', first); await store.newConversation(); await store.newConversation('last', last); await flush()
    expect(component!.root.find('textarea')!.value).toBe('Remember this too')
    await send(); await flush()
    expect(first).not.toHaveBeenCalled()
    expect(last).toHaveBeenCalledExactlyOnceWith('created')
    expect(api.submit).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ text: 'Remember this too' }))
    expect(drafts.get('created')).toBe('')
    await restart()
    expect(component!.root.find('textarea')!.value).toBe('')
  })
  it('hands the first draft to the new chat before clearing Home, even if sending is refused', async () => {
    Object.assign(api, { submit: async () => ({ ok: false, error: { code: 'bad_request', message: 'Too long', disposition: 'rejected' } }) })
    component!.root.find('textarea')!.type('Keep me')
    await send(); await flush()
    expect(api.setDraft.mock.calls.slice(-2)).toEqual([['created', 'Keep me'], ['local:home:new', '']])
    expect(component!.root.find('textarea')!.value).toBe('Keep me')
  })
  it('replaces the Home placeholder from the core title event and ignores a stale snapshot', async () => {
    component!.root.find('textarea')!.type('Can you fix the ChatGPT model picker?')
    await send(); await flush()
    expect(api.createConversation).toHaveBeenCalledWith(expect.objectContaining({ title: 'New chat' }))
    const list = mount((await import('../../src/renderer/src/components/ConversationList.vue')).default)
    try {
      const conversation = { ...chat('created'), title: 'Fix the ChatGPT model picker', rev: 2 }
      store.applyEvent({ type: 'conversation.updated', seq: 4, cursor: '4', at: conversation.updated_at,
        entity: { kind: 'conversation', id: conversation.id, rev: 2 }, payload: { conversation } })
      await flush()
      expect(list.root.named(conversation.title).props['aria-current']).toBe('page')
      await store.loadConversation('created'); await flush()
      expect(list.root.named(conversation.title).props['aria-current']).toBe('page')
    } finally { list.unmount() }
  })
  it('keeps the first message local if the core refuses conversation creation at send time', async () => {
    const create = vi.fn(async () => ({ ok: false, error: { code: 'capability_unavailable', message: 'Unavailable', disposition: 'not_dispatched' } }))
    Object.assign(api, { createConversation: create })
    const editor = component!.root.find('textarea')!
    editor.type('keep this draft')
    await send(); await flush()
    expect(create).toHaveBeenCalledOnce()
    expect(store.state.notice).toBe('Conversations are unavailable in this core.')
    expect(store.state.activeId).toBeNull()
    expect(api.submit).not.toHaveBeenCalled()
    expect(editor.value).toBe('keep this draft')
  })
  it('never sends or navigates from a delayed creation after leaving Home', async () => {
    let finish!: (answer: ReturnType<typeof ok>) => void
    api.createConversation.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    component!.root.find('textarea')!.type('unsent')
    const first = send(); await flush()
    await store.select('elsewhere')
    finish(ok({ conversation: chat('created') })); await first; await flush()
    expect(store.state.activeId).toBe('elsewhere')
    expect(api.submit).not.toHaveBeenCalled()
    await store.newConversation(); await flush()
    expect(component!.root.find('textarea')!.value).toBe('unsent')
  })
  it('shows both buttons with a draft, and Stop leaves that draft alone', async () => {
    await store.select('active'); await flush()
    store.state.views.active!.running = { request_id: 'r', generation: 1, started_at: chat('active').updated_at }
    await flush()
    const root = component!.root
    expect(root.findAll(n => n.props.type === 'submit')).toHaveLength(0)
    root.find('textarea')!.type('keep this'); await flush()
    expect(root.findAll(n => n.props.type === 'submit')).toHaveLength(1)
    root.named('Stop the current task').fire('click', { detail: 0 }); await flush()
    expect(api.stop).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ request_id: 'r', conversation_id: 'active', generation: 1 }))
    expect(api.submit).not.toHaveBeenCalled()
    expect(root.find('textarea')!.value).toBe('keep this')
  })
  it('marks what Home showed as read, tells a failed run apart and lists more on request', async () => {
    const chats = Array.from({ length: 7 }, (_, i) => ({ ...chat(`n${i}`), title: `Chat ${i}`, unread: 1, updated_at: new Date(Date.UTC(2026, 9, 4, 12, 30 - i)).toISOString() }))
    store.state.conversations = chats
    api.snapshotConversation.mockImplementation(async ({ conversation_id: id }) => {
      if (id === 'n2') throw new Error('closed')
      return ok({ conversation: chats.find(c => c.id === id), messages: { items: [{ id: `m-${id}`, role: 'assistant', text: `**Answer** ${id}` }] }, queued: [], running: null,
        unresolved: id === 'n3' ? [{ request_id: 'r', generation: 1 }] : id === 'n4' ? [{ request_id: 'r', generation: 0 }] : [], recent: [{ request_id: 'r', generation: 1, outcome: id === 'n1' ? 'failed' : 'completed' }] }) as never
    })
    const markRead = vi.fn(async ({ id }: { id: string }) => id === 'n1' ? { ok: false, error: { code: 'internal', message: 'The disk is full.', disposition: 'not_dispatched' } }
      : ok({ conversation: { ...chats.find(c => c.id === id), unread: 0, rev: 2 } }))
    Object.assign(api, { markRead })
    const away = mount((await import('../../src/renderer/src/components/AwayList.vue')).default)
    try {
      await flush()
      const items = () => away.root.findAll(n => n.props.class === 'away-item').map(n => n.textContent())
      expect(items()).toHaveLength(5)
      expect(items()[0]).toContain('Answer n0')
      expect(items()[1]).toContain('Needs attention')
      expect(items()[2]).toContain('New activity') // its preview could not be read
      expect(items()[3]).toContain('Needs attention') // something there was never confirmed
      expect(items()[4]).not.toContain('Needs attention') // that was an earlier try
      const mark = away.root.button('Mark shown as read')
      await mark.fire('click'); await flush()
      expect(markRead.mock.calls.map(([params]) => params)).toEqual(['n0', 'n1', 'n3', 'n4'].map(id => ({ id, through_message_id: `m-${id}` })))
      expect(store.state.notice).toContain('The disk is full.')
      expect(items()[0]).toContain('Needs attention') // the four marked ones left, the failed one stayed
      store.state.conversations = [...chats.slice(0, 6), { ...chats[6]!, updated_at: '2026-10-01T10:00:00Z' }].map(c => ({ ...c, unread: 1, rev: 3 })); await flush()
      expect(items()).toHaveLength(5)
      away.root.button('Show more').fire('click'); await flush()
      expect(items()).toHaveLength(7)
      expect(away.root.findAll(n => n.tag === 'button' && n.textContent() === 'Show more')).toHaveLength(0)
    } finally { away.unmount() }
  })
})
