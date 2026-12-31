// The combined sidebar and header on Vue's plain-object renderer.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flush, mount, type Host } from './component-host'
import Sidebar from '../../src/renderer/src/components/Sidebar.vue'
import ChatStatus from '../../src/renderer/src/components/ChatStatus.vue'
import appIcon from '../../resources/icon.svg'
import { state } from '../../src/renderer/src/store'
import { work } from '../../src/renderer/src/stores/work'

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
    expect(named(root, 'Work').props['aria-expanded']).toBe(false)
    // Icons are decorative; each button's name is its label.
    expect(root.findAll((host) => host.tag === 'svg').every((svg) => svg.props['aria-hidden'] === 'true')).toBe(true)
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
})
