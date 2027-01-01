// The combined sidebar and header on Vue's plain-object renderer.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flush, mount, type Host } from './component-host'
import Sidebar from '../../src/renderer/src/components/Sidebar.vue'
import ChatStatus from '../../src/renderer/src/components/ChatStatus.vue'
import appIcon from '../../resources/icon.svg'
import { markReadIfAttentive, state } from '../../src/renderer/src/store'
import { work } from '../../src/renderer/src/stores/work'
import App from '../../src/renderer/src/App.vue'

vi.mock('../../src/renderer/src/store', async original => ({
  ...await original<typeof import('../../src/renderer/src/store')>(), init: vi.fn()
}))
vi.mock('../../src/renderer/src/components/ConversationList.vue', () => ({ default: { render: () => null } }))
vi.mock('../../src/renderer/src/components/MessageList.vue', () => ({ default: { render: () => null } }))
vi.mock('../../src/renderer/src/components/Composer.vue', () => ({ default: { render: () => null } }))
vi.mock('../../src/renderer/src/views/Settings.vue', () => ({ default: { render: () => null } }))

function named(root: Host, label: string): Host {
  const found = root.findAll((host) => host.tag === 'button' && host.props['aria-label'] === label)
  if (found.length !== 1) throw new Error(`expected one "${label}" button, found ${found.length}`)
  return found[0]!
}

describe('the sidebar', () => {
  it('uses the bundled app SVG as the decorative logo in both themes', async () => {
    const { root, unmount } = mount(Sidebar)
    for (const dark of [true, false]) {
      state.dark = dark
      await flush()
      const mark = root.findAll((node) => node.props.class === 'rail-mark')[0]!
      const logo = mark.find('img')!
      expect(mark.props['aria-hidden']).toBe('true')
      expect(logo.props.src).toBe(appIcon)
      expect(logo.props.alt).toBe('')
      expect(logo.props.width).toBe(32)
      expect(logo.props.height).toBe(32)
      expect(mark.find('svg')).toBeUndefined()
    }
    unmount()
  })
  const setAppearance = vi.fn(async (appearance: string) => ({ ok: true, result: { appearance } }))
  beforeEach(() => {
    vi.stubGlobal('window', { odin: { setAppearance } })
    state.view = 'chat'
    state.dark = true
    state.appearance = 'system'
    work.open = false
    work.items = []
    state.activeId = null
    state.homeDraft = null
    state.search.open = false
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    setAppearance.mockClear()
  })

  it('names every control and can collapse the sidebar', async () => {
    const collapse = vi.fn()
    const { root, unmount } = mount(Sidebar, { onCollapse: collapse })
    await flush()
    const nav = root.find('aside')!
    expect(nav.props['aria-label']).toBe('Odin')
    named(root, 'Close sidebar').fire('click')
    expect(collapse).toHaveBeenCalledOnce()
    expect(named(root, 'Settings').props.title).toBe('Settings (Ctrl+,)')
    named(root, 'Settings').fire('click')
    expect(state.view).toBe('settings')
    expect(named(root, 'Work').props['aria-expanded']).toBe(false)
    // Icons are decorative; each button's name is its label.
    expect(root.findAll((host) => host.tag === 'svg').every((svg) => svg.props['aria-hidden'] === 'true')).toBe(true)
    unmount()
  })

  function shell(width: number) {
    const changes = new Set<() => void>()
    const matchMedia = (query: string) => ({
      get matches() { return width < Number(query.match(/(\d+)px/)?.[1]) },
      addEventListener: (_: string, fn: () => void) => changes.add(fn),
      removeEventListener: (_: string, fn: () => void) => changes.delete(fn)
    })
    const focus = vi.fn()
    const querySelector = vi.fn(() => ({ focus }))
    vi.stubGlobal('document', { activeElement: null, body: {}, querySelector })
    vi.stubGlobal('window', { addEventListener: vi.fn(), removeEventListener: vi.fn(), matchMedia,
      odin: { workList: async () => ({ ok: true, result: { items: [] } }) } })
    const view = mount(App)
    return { ...view, changes, focus, querySelector, resize: async (size: number) => {
      width = size
      changes.forEach(change => change())
      await flush()
    } }
  }

  it.each([980, 900, 760])('folds only for Work at %i px and restores the list on close', async width => {
    const { root, resize, unmount, changes } = shell(width)
    const sidebar = root.find('aside')!
    expect(sidebar.style.display).not.toBe('none')
    named(root, 'Work').fire('click')
    await flush()
    expect(sidebar.style.display).toBe('none')
    expect(root.find('main')!.props.inert).toBe(false)
    expect(named(root, 'New chat').props.title).toBe('New chat')
    await resize(1100)
    expect(sidebar.style.display).not.toBe('none')
    await resize(width)
    expect(sidebar.style.display).toBe('none')
    named(root, 'Close work').fire('click')
    await flush()
    expect(sidebar.style.display).not.toBe('none')
    expect(root.find('header')!.findAll(node => node.props['aria-label'] === 'New chat')).toHaveLength(0)
    named(root, 'Work').fire('click')
    await flush()
    named(root, 'Open sidebar').fire('click')
    await flush()
    expect(work.open).toBe(false)
    expect(sidebar.style.display).not.toBe('none')
    unmount()
    expect(changes.size).toBe(0)
  })

  it('keeps a manual fold through Work and resize, and starts a chat with message focus', async () => {
    state.activeId = 'existing'
    const { root, resize, focus, querySelector, unmount } = shell(1280)
    named(root, 'Close sidebar').fire('click')
    await flush()
    work.open = true
    await resize(900)
    named(root, 'Close work').fire('click')
    await resize(1280)
    expect(root.find('aside')!.style.display).toBe('none')
    focus.mockClear()
    const button = named(root.find('header')!, 'New chat')
    expect(button.props.title).toBe('New chat')
    await button.fire('click')
    expect(state.activeId).toBeNull()
    expect(state.homeDraft).toBeTruthy()
    expect(querySelector).toHaveBeenLastCalledWith('textarea[aria-label="Message"]')
    expect(focus).toHaveBeenCalledOnce()
    unmount()
  })

  it('keeps a covered chat unread until Work no longer covers it', async () => {
    const { resize, unmount } = shell(720)
    const markRead = vi.fn(async () => ({ ok: false }))
    Object.assign(document, { visibilityState: 'visible', hasFocus: () => true })
    Object.assign(window.odin, { markRead })
    state.activeId = 'covered'
    state.conversations = [{ id: 'covered', title: 'Covered', rev: 2, unread: 1, archived: false, parent_id: null, updated_at: '' }]
    state.views.covered = { status: 'ready', epoch: state.recoveryEpoch, hasData: true, loadEpoch: 0, watermark: 2,
      loadToken: 0, held: [], messages: [{ id: 'reply', role: 'assistant', text: 'Finished', created_at: '' }],
      hasMore: false, loadingOlder: false, running: null, queued: [], recent: [], unresolved: [], tools: {}, controls: {} }
    try {
      work.open = true; await flush()
      await markReadIfAttentive('covered')
      expect(markRead).not.toHaveBeenCalled()
      await resize(760)
      expect(markRead).toHaveBeenCalledExactlyOnceWith({ id: 'covered', through_message_id: 'reply' })
    } finally { unmount(); state.conversations = []; delete state.views.covered }
  })

  it('makes Work modal only below 760 and moves focus inside on resize', async () => {
    const { root, resize, unmount } = shell(720)
    named(root, 'Open sidebar').fire('click')
    await flush()
    named(root, 'Work').fire('click')
    await flush()
    const panel = root.findAll(node => node.props['aria-label'] === 'Work' && node.tag === 'section')[0]!
    expect(panel.props).toMatchObject({ role: 'dialog', 'aria-modal': true })
    expect(root.find('main')!.props.inert).toBe(true)
    await resize(760)
    expect(panel.props.role).toBeUndefined()
    expect(root.find('main')!.props.inert).toBe(false)
    const focus = vi.fn()
    Object.assign(panel, { contains: () => false })
    Object.assign(named(root, 'Refresh work'), { focus })
    await resize(720)
    expect(focus).toHaveBeenCalledOnce()
    panel.fire('keydown', { key: 'Escape', preventDefault: vi.fn(), stopPropagation: vi.fn() })
    await flush()
    expect(work.open).toBe(false)
    expect(root.find('main')!.props.inert).toBe(false)
    expect(root.find('aside')!.style.display).toBe('none')
    unmount()
  })

  it('switches to the other theme and saves the choice through the bridge', async () => {
    const { root, unmount } = mount(ChatStatus)
    await flush()
    named(root, 'Switch to light theme').fire('click')
    await flush()
    expect(setAppearance).toHaveBeenCalledExactlyOnceWith('light')
    expect(state.appearance).toBe('light')
    // The theme in effect comes from the page's colour scheme, which the saved choice drives.
    state.dark = false
    await flush()
    named(root, 'Switch to dark theme').fire('click')
    await flush()
    expect(setAppearance).toHaveBeenLastCalledWith('dark')
    expect(state.appearance).toBe('dark')
    unmount()
  })

  it('counts active work in the Work name and opens Work beside the chat, also from settings', async () => {
    work.items = [
      { id: 'a', kind: 'agent', state: 'running' }, { id: 'p', kind: 'process', state: 'stopping' },
      { id: 'd', kind: 'task', state: 'completed' }
    ] as never
    const { root, unmount } = mount(Sidebar)
    await flush()
    const button = named(root, 'Work, 2 active')
    expect(button.textContent()).toContain('2')
    button.fire('click')
    await flush()
    expect(work.open).toBe(true)
    expect(named(root, 'Work, 2 active').props['aria-expanded']).toBe(true)
    named(root, 'Work, 2 active').fire('click')
    await flush()
    expect(work.open).toBe(false)
    state.view = 'settings'
    await flush()
    named(root, 'Work, 2 active').fire('click')
    await flush()
    expect(state.view).toBe('chat')
    expect(work.open).toBe(true)
    unmount()
  })
  it('closes the chat list over a small window with Escape, unless something in it used the key', async () => {
    const { root, unmount } = shell(720)
    const key = vi.mocked(window.addEventListener).mock.calls.find(([type]) => type === 'keydown')![1] as (event: unknown) => void
    const sidebar = root.find('aside')!
    named(root, 'Open sidebar').fire('click'); await flush()
    expect(root.find('main')!.props.inert).toBe(true)
    key({ key: 'Escape', defaultPrevented: true }); await flush()
    expect(sidebar.style.display).not.toBe('none')
    key({ key: 'Escape', defaultPrevented: false }); await flush()
    expect(sidebar.style.display).toBe('none')
    expect(root.find('main')!.props.inert).toBe(false)
    named(root.find('header')!, 'Search chats').fire('click')
    expect(state.search.open).toBe(true)
    state.search.open = false
    unmount()
  })

  it('greets in an empty chat until something is on its way there', async () => {
    state.conversations = [{ id: 'c', title: 'Disks', rev: 1, parent_id: null, unread: 0, archived: false, updated_at: '2027-01-01T00:00:00Z' }]
    state.views = { c: { hasData: true, messages: [], running: null, queued: [], unresolved: [], recent: [] } } as never
    state.activeId = 'c'
    const { root, unmount } = shell(1280)
    await flush()
    const greets = () => (root.find('main')!.props.class as string).includes('home')
    try {
      expect(root.find('h1')!.textContent()).toBe('New chat')
      state.pending = [{ client_submission_id: '1', conversation_id: 'other', text: 'x', status: 'sending' }]; await flush()
      expect(greets()).toBe(true)
      state.pending = [{ client_submission_id: '2', conversation_id: 'c', text: 'x', status: 'sending' }]; await flush()
      expect(greets()).toBe(false)
      expect(root.find('h1')!.textContent()).toBe('Disks')
    } finally { unmount(); state.pending = []; state.conversations = []; state.views = {} }
  })
})
