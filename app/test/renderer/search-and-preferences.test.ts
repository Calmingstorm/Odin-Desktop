import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import { flush, Host, mount, type Mounted } from './component-host'

let view: Mounted | undefined
let active: Host | null
const search = vi.fn()
const latest = vi.fn()
const focus = vi.fn()
const showModal = vi.fn()
const chat = (id: string) => ({ id, title: `Chat ${id}`, updated_at: '2026-03-01T12:00:00Z' })
const hit = (id: string) => ({ conversation_id: id, message_id: id, snippet: `Message ${id}`, created_at: '2026-03-01T12:00:00Z' })

function makeState() {
  return reactive({
    settingsSection: 'general', settingsTarget: '', view: 'settings',
    conversations: [chat('one'), chat('two')],
    search: { open: true, query: '', hits: [] as ReturnType<typeof hit>[], nextCursor: null, error: '', loading: false }
  })
}
let state: ReturnType<typeof makeState>

beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
  active = null
  state = makeState()
  vi.stubGlobal('window', { odin: {} })
  vi.stubGlobal('document', {
    get activeElement() { return active },
    getElementById: vi.fn(() => ({ focus })), body: new Host('body')
  })
  // The object renderer doesn't implement native dialogs or focus.
  Object.assign(Host.prototype, {
    __v_skip: true, showModal, focus(this: Host) { active = this },
    contains(this: Host, node: Host) { return this.findAll((child) => child === node).length > 0 },
    querySelectorAll(this: Host) { return this.findAll((node) => node.tag === 'button' && !node.props['aria-disabled']) }
  })
  search.mockImplementation((query: string, ids?: string[]) => {
    state.search.query = query
    state.search.hits = (ids ?? ['one', 'two']).map(hit)
  })
  vi.doMock('../../src/renderer/src/store', () => ({ state, runSearch: search, openLatest: latest, jumpTo: vi.fn(), moreResults: vi.fn() }))
})

afterEach(() => {
  view?.unmount()
  view = undefined
  for (const key of ['__v_skip', 'showModal', 'focus', 'contains', 'querySelectorAll']) Reflect.deleteProperty(Host.prototype, key)
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('opens a modal and scopes live results to a folder', async () => {
  const { library } = await import('../../src/renderer/src/library')
  library.folders.push({ id: 'f', name: 'Research', tint: 'Sage', expanded: true })
  library.membership = { one: 'f' }
  view = mount((await import('../../src/renderer/src/components/SearchPanel.vue')).default)
  const { root } = view
  const input = root.find('input')!
  expect(showModal).toHaveBeenCalledOnce()
  expect(active).toBe(input)
  expect(root.textContent()).toContain('Suggested chats')
  const folder = root.findAll((node) => node.props['aria-label'] === 'Folders')[0]!.find('button')!
  expect(folder.textContent()).toContain('Research')
  expect(folder.textContent()).toContain('1 chat')
  folder.fire('click')
  await flush()
  expect(root.textContent()).not.toContain('Chat two')
  vi.useFakeTimers()
  input.type('mess')
  input.type('message')
  expect(search).not.toHaveBeenCalled()
  await vi.advanceTimersByTimeAsync(250)
  await flush()
  expect(search).toHaveBeenCalledExactlyOnceWith('message', ['one'])
  expect(root.textContent()).toContain('Message one')
  expect(root.textContent()).not.toContain('Message two')
  root.named('Research: search all chats').fire('click')
  await flush()
  expect(search).toHaveBeenCalledTimes(2)
  expect(search).toHaveBeenLastCalledWith('message')
  expect(input.value).toBe('message')
  expect(root.textContent()).toContain('Message two')
  input.type('')
  await flush()
  expect(root.textContent()).toContain('Chat two')
  const dialog = root.find('dialog')!
  dialog.fire('keydown', { key: 'ArrowDown', target: input, preventDefault() {} })
  expect(active?.tag).toBe('button')
  await active!.fire('click')
  expect(latest).toHaveBeenCalledWith('one')
  expect(state.search.open).toBe(false)
})

it('does not fall back to searching everywhere when a folder is empty', async () => {
  const { library } = await import('../../src/renderer/src/library')
  library.folders.push({ id: 'f', name: 'Research', tint: 'Sage', expanded: false })
  view = mount((await import('../../src/renderer/src/components/SearchPanel.vue')).default)
  view.root.findAll(n => n.props['aria-label'] === 'Folders')[0]!.find('button')!.fire('click')
  await flush()
  view.root.find('input')!.type('one')
  view.root.find('form')!.fire('submit', { preventDefault() {} })
  expect(search).toHaveBeenCalledWith('one', [])
  await flush()
  expect(view.root.textContent()).not.toContain('Message one')
})

it('cancels the debounce when Escape dismisses the finder', async () => {
  view = mount((await import('../../src/renderer/src/components/SearchPanel.vue')).default)
  vi.useFakeTimers()
  view.root.find('input')!.type('pending')
  view.root.find('dialog')!.fire('keydown', { key: 'Escape', preventDefault() {}, stopPropagation() {} })
  expect(state.search.open).toBe(false)
  view.unmount()
  view = undefined
  await vi.advanceTimersByTimeAsync(300)
  expect(search).not.toHaveBeenCalled()
})

it('finds local and advanced settings by presentation copy, never schema values or unknown keys', async () => {
  const panel = () => ({ default: { render: () => null } })
  for (const name of ['General', 'Advanced', 'DataPrivacy', 'Hosts', 'Mcp', 'Personality', 'Skills', 'Tools', 'Work']) {
    vi.doMock(`../../src/renderer/src/views/settings/${name}.vue`, panel)
  }
  vi.doMock('../../src/renderer/src/components/CodexAccounts.vue', panel)
  vi.doMock('../../src/renderer/src/stores/settings', () => ({
    loadSettings: vi.fn(), onSettingsMount: vi.fn(), settings: { meta: { fields: [
      { path: 'attachments.retention_hours', desired: 'sensitive' }, { path: 'unlisted.key' }
    ] } }
  }))
  view = mount((await import('../../src/renderer/src/views/Settings.vue')).default)
  const input = view.root.find('input')!
  for (const query of ['sensitive', 'unlisted']) {
    input.type(query)
    await flush()
    expect(view.root.textContent()).toContain('No matches.')
  }
  input.type('live progress')
  await flush()
  expect(view.root.textContent()).toContain('Show updates while working')
  input.fire('keydown', { key: 'Enter' })
  await flush()
  expect(document.getElementById).toHaveBeenCalledWith('activity-preview')
  input.type('attachment retention')
  await flush()
  input.fire('keydown', { key: 'Enter' })
  await flush()
  expect(state.settingsSection).toBe('advanced')
  expect(document.getElementById).toHaveBeenCalledWith('settings-curated-attachments.retention_hours')
  expect(focus).toHaveBeenCalledTimes(2)
})
it('opens the first result with Enter, asks again while a search waits or failed, and closes beside the panel', async () => {
  view = mount((await import('../../src/renderer/src/components/SearchPanel.vue')).default)
  const { root } = view
  const input = root.find('input')!, dialog = root.find('dialog')!
  const enter = async () => { dialog.fire('keydown', { key: 'Enter', target: input, preventDefault() {} }); await flush() }
  vi.useFakeTimers()
  search.mockImplementationOnce((query: string) => { state.search.query = query; state.search.hits = []; state.search.error = 'The index is busy.' })
  input.type('back'); await flush()
  await enter()
  expect(search).toHaveBeenCalledExactlyOnceWith('back') // no need to wait for the typing pause
  await vi.advanceTimersByTimeAsync(300); await flush()
  expect(search).toHaveBeenCalledTimes(1)
  search.mockImplementation((query: string) => { Object.assign(state.search, { query, error: '', hits: [hit('two')] }) })
  await enter()
  expect(search).toHaveBeenCalledTimes(2)
  const clicked = vi.fn()
  Object.assign(Host.prototype, { click: clicked })
  await enter()
  expect(clicked).toHaveBeenCalledOnce()
  expect(active!.textContent()).toContain('Message two')
  expect(search).toHaveBeenCalledTimes(2)
  Reflect.deleteProperty(Host.prototype, 'click')
  Object.assign(dialog, { getBoundingClientRect: () => ({ left: 100, right: 500, top: 50, bottom: 400 }) })
  const beside = (clientX: number, clientY: number) => dialog.fire(Object.keys(dialog.props).includes('onClick') ? 'click' : 'clickSelf', { target: dialog, currentTarget: dialog, clientX, clientY })
  beside(300, 200)
  expect(state.search.open).toBe(true)
  beside(90, 200)
  expect(state.search.open).toBe(false)
})
