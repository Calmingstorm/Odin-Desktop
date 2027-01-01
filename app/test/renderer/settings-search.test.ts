// Settings by keyboard: search, moving through the matches, and what Escape closes, with the real pages and stores.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ConfigField } from '../../src/shared/api'
import { flush, mount, type Host, type Mounted } from './component-host'
import { openPage, press } from './page'

const field = (path: string, extra: Partial<ConfigField> = {}): ConfigField => ({ path, label: path, description: '', type: 'boolean', enum: null,
  constraints: {}, default: false, nullable: false, sensitivity: 'public', apply_mode: 'live_read', apply_handler: null, restart_reason: null,
  activation_policy: null, consumers: [], save_effect: '', runtime_effect: null, desired: false, effective: false, configured: true,
  pending_restart: false, apply_state: 'applied', ...extra })

let page: ReturnType<typeof openPage>
let view: Mounted
let state: typeof import('../../src/renderer/src/store')['state']
let schema: () => Promise<unknown>
const exitOdin = vi.fn(async () => ({ ok: true, result: null }) as unknown)
const box = (): Host => view.root.find('input')!
const matches = (): Host[] => view.root.querySelectorAll('.settings-match')
const title = (): string => view.root.querySelector('#settings-section-title')!.textContent()
const focused = (): Host => page.page.activeElement

beforeEach(async () => {
  vi.resetModules()
  page = openPage()
  schema = async () => ({ ok: true, result: { schema_version: 1, revision: 'r1', status: { counts: {}, desired_revision: 'r1', effective_revision: 'r1' },
    fields: [field('learning.enabled'), field('browser.enabled')] } })
  const unavailable = async () => ({ ok: false, error: { code: 'capability_unavailable', message: 'Not here', disposition: 'not_dispatched' } })
  vi.stubGlobal('window', { odin: new Proxy({}, { get: (_, name) => name === 'settingsSchema' ? () => schema() : name === 'exitOdin' ? exitOdin : unavailable }) })
  ;({ state } = await import('../../src/renderer/src/store'))
  state.view = 'settings'
  state.settingsSection = 'general'
  await open()
})
afterEach(() => { view.unmount(); page.close(); vi.unstubAllGlobals(); exitOdin.mockClear() })

async function open(): Promise<void> {
  view = page.show(mount((await import('../../src/renderer/src/views/Settings.vue')).default))
  await flush()
  // The component reads `textContent` of what it looks up as the value it is in a browser.
  const body = view.root.querySelector('.settings-body')!, elements = new Map<Host, Host>()
  const element = (node: Host): Host => elements.get(node) ?? elements.set(node, new Proxy(node, { get: (host, key) =>
    key === 'textContent' ? host.textContent() : Reflect.get(host, key, host) })).get(node)!
  Object.assign(body, { querySelectorAll: (selector: string) => view.root.querySelectorAll(selector).map(element) })
}
async function key(name: string, target: Host = focused(), extra: Record<string, unknown> = {}) {
  const event = press(name, target, extra)
  target.fire('keydown', event)
  await flush()
  return event
}
async function escape(target: Host, extra: Record<string, unknown> = {}) {
  const event = press('Escape', target, extra)
  ;(view.root.find('main')!.props.onKeydown as (event: unknown) => void)(event)
  await flush()
  return event
}

describe('finding a setting by keyboard', () => {
  it('walks the matches with the arrows and opens the best one with Enter', async () => {
    box().focus()
    await key('ArrowDown'); await key('Enter')
    expect(focused()).toBe(box()) // nothing searched yet
    expect(title()).toBe('General')
    box().type('tool'); await flush()
    const rows = matches()
    expect(rows.length).toBeGreaterThan(3)
    expect((await key('ArrowDown')).preventDefault).toHaveBeenCalledOnce()
    expect(focused().props).toBe(rows[0]!.props)
    await key('ArrowDown'); expect(focused().props).toBe(rows[1]!.props)
    await key('ArrowUp'); await key('ArrowUp')
    expect(focused()).toBe(box())
    await key('ArrowUp'); expect(focused().props).toBe(rows.at(-1)!.props)
    expect((await key('a', rows[0]!)).preventDefault).not.toHaveBeenCalled()
    await key('Enter', box(), { isComposing: true })
    expect(title()).toBe('General')
    box().type('timeouts'); await flush()
    await key('Enter', box())
    expect(title()).toBe('Tools')
    expect(box().value).toBe('')
  })

  it('offers a way back when nothing matches', async () => {
    box().type('zebra'); await flush()
    expect(matches()).toHaveLength(0)
    expect(view.root.textContent()).toContain('No matches.')
    await key('Enter', box())
    expect(title()).toBe('General')
    view.root.button('Clear search').click(); await flush()
    expect(box().value).toBe('')
    expect(focused()).toBe(box())
  })

  it('opens the part of a page that holds the match', async () => {
    const selected = () => view.root.querySelectorAll('.settings-subnav button').find((node) => node.props['aria-pressed'])!.textContent()
    const go = async (text: string, label: string) => {
      box().type(text); await flush()
      const row = matches().find((node) => node.find('span')!.children[0]!.textContent() === label)!
      row.click(); await flush()
    }
    await go('audit', 'Usage, logs and audit')
    expect(title()).toBe('Data and privacy')
    expect(selected()).toBe('Usage, logs and audit')
    expect(focused().props['aria-current']).toBe('page')
    await go('archive', 'Conversations')
    expect(selected()).toBe('Conversations')
    await go('cron', 'Schedules')
    expect(title()).toBe('Work')
    expect(focused().tag).toBe('h3')
    await (view.setup.reveal as (path: string) => Promise<void>)('learning.enabled'); await flush()
    expect(selected()).toBe('Memory and knowledge')
  })
})

describe('Escape in settings', () => {
  it('clears a search first, then goes back to the chat', async () => {
    box().type('tool'); await flush()
    matches()[0]!.focus()
    expect((await escape(matches()[0]!)).preventDefault).toHaveBeenCalledOnce()
    expect(box().value).toBe('')
    expect(focused()).toBe(box())
    expect(state.view).toBe('settings')
    await escape(box())
    expect(state.view).toBe('chat')
  })

  it('leaves the page open while typing in a field, inside a dialog and for a key already used', async () => {
    const body = view.root.querySelector('.settings-body')!
    const at = (selector: string) => Object.assign(Object.create(body) as Host, { closest: (asked: string) => asked.includes(selector) ? body : null })
    await escape(at('textarea'))
    await escape(at('[role="menu"]'))
    await escape(body, { defaultPrevented: true })
    await escape(body, { isComposing: true })
    expect(state.view).toBe('settings')
    await escape(body)
    expect(state.view).toBe('chat')
    state.view = 'settings'
    view.root.named('Close settings').click()
    expect(state.view).toBe('chat')
  })
})

describe('what settings says about itself', () => {
  it('reads again after a failed read', async () => {
    const good = schema
    schema = async () => ({ ok: false, error: { code: 'internal', message: 'The settings file is busy.', disposition: 'not_dispatched' } })
    await (await import('../../src/renderer/src/stores/settings')).loadSettings(true); await flush()
    expect(view.root.textContent()).toContain('The settings file is busy.')
    schema = good
    view.root.button('Try again').click(); await flush()
    expect(view.root.textContent()).not.toContain('The settings file is busy.')
  })

  it('names what waits for a restart, leads there and asks Odin to close', async () => {
    schema = async () => ({ ok: true, result: { schema_version: 1, revision: 'r2', status: { counts: {}, desired_revision: 'r2', effective_revision: 'r1' },
      fields: [field('learning.enabled', { desired: true, pending_restart: true, apply_state: 'restart_pending' as ConfigField['apply_state'] })] } })
    await (await import('../../src/renderer/src/stores/settings')).loadSettings(true); await flush()
    const notice = view.root.querySelector('.settings-restart')!
    expect(notice.textContent()).toContain('Some changes need Odin to restart.')
    notice.querySelector('.settings-actions button')!.click(); await flush()
    expect(title()).toBe('Data and privacy')
    view.root.button('Exit Odin').click(); await flush()
    expect(view.root.textContent()).toContain('Odin is closing…')
    exitOdin.mockRejectedValueOnce(new Error('closed'))
    view.root.button('Exit Odin').click(); await flush()
    expect(view.root.textContent()).toContain('Use Exit Odin in the application menu.')
  })
})
