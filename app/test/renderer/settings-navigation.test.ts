import { setImmediate as settle } from 'node:timers/promises'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { ManagementCalls, SettingsSetParams, ToolTimeouts } from '../../src/shared/api'
import { mount, type Host, type Mounted } from './component-host'

let page: Mounted
let release: () => void
let saved: { browser: boolean; parseTime: boolean; files: boolean; timeouts: ToolTimeouts }

beforeEach(async () => {
  vi.resetModules()
  saved = { browser: false, parseTime: true, files: true, timeouts: { default_timeout: 300, overrides: { parse_time: 15 } } }
  const gate = new Promise<void>((resolve) => { release = resolve })

  // The core handles these calls in arrival order. A read sent during the Browser save
  // waits for it, but still runs before any command the renderer hasn't sent yet.
  let tail: Promise<unknown> = Promise.resolve()
  function serial<T>(run: (params: T) => unknown) {
    return (params: T) => (tail = tail.then(() => run(params)))
  }
  let seq = 1
  const revision = () => `r${seq}`
  const stale = { ok: false, error: { code: 'stale_binding', message: 'Settings changed elsewhere', disposition: 'stale_binding' } }
  const ok = (result: unknown) => ({ ok: true, result })
  function changed(path: string, read: () => unknown) {
    const previous_rev = revision()
    seq++
    const rev = revision()
    applyEvent({ type: 'settings.changed', seq, cursor: String(seq), at: '', entity: { kind: 'settings', id: 'test' },
      payload: { rev, paths: [path], restart_required: false } })
    return { ...ok(read()), settings_change: { previous_rev, rev } }
  }
  const schema = () => ({
    schema_version: 1, revision: revision(), status: { counts: {}, desired_revision: revision(), effective_revision: revision() },
    fields: [{ path: 'browser.enabled', label: 'Browser', description: '', type: 'boolean', default: false, constraints: {},
      enum: null, nullable: false, apply_mode: 'live_read', apply_handler: null, sensitivity: 'public', consumers: [],
      activation_policy: null, save_effect: '', runtime_effect: null, pending_restart: false, restart_reason: null,
      desired: saved.browser, effective: saved.browser, configured: true, apply_state: 'applied' }]
  })
  const inventory = () => ({
    tools: [{ name: 'parse_time', description: 'Read time', enabled: saved.parseTime, state: saved.parseTime ? 'available' : 'disabled', input_schema: {} }],
    global_enabled: true, disabled_count: saved.parseTime ? 0 : 1
  })
  const timeouts = () => structuredClone(saved.timeouts)
  const status = () => ({
    revision: revision(), enabled: true, server_count: 1, connected_count: Number(saved.files),
    max_published_tools_per_server: 40, max_published_tools_global: 40,
    servers: [{ name: 'files', enabled: saved.files, transport: 'stdio', state: saved.files ? 'connected' : 'disabled',
      header_keys: [], env_keys: [], last_error: '', published_count: 0, discovered_count: 0 }]
  })
  const unavailable = serial(() => ({ ok: false, error: { code: 'capability_unavailable', message: 'Not available' } }))
  const odin = {
    healthGet: unavailable, computerStatus: unavailable,
    settingsSchema: serial(() => ok(schema())),
    settingsSet: serial(async ({ expected_revision, changes }: SettingsSetParams) => {
      await gate
      if (expected_revision !== revision()) return stale
      saved.browser = changes.some((change) => change.path === 'browser.enabled' && 'value' in change && change.value === true)
      return changed('browser.enabled', schema)
    }),
    toolsList: serial(() => ok(inventory())),
    toolsSetEnabled: serial(({ name, enabled }: ManagementCalls['toolsSetEnabled'][0]) => {
      if (name === 'parse_time') saved.parseTime = enabled
      return changed('tools.disabled_tools', inventory)
    }),
    toolsTimeoutsGet: serial(() => ok(timeouts())),
    toolsTimeoutsSet: serial((params: ToolTimeouts) => {
      const path = params.default_timeout === saved.timeouts.default_timeout ? 'tools.tool_timeouts' : 'tools.command_timeout_seconds'
      saved.timeouts = structuredClone(params)
      return changed(path, timeouts)
    }),
    mcpStatus: serial(() => ok(status())),
    mcpSetEnabled: serial(({ expected_revision, name, enabled }: ManagementCalls['mcpSetEnabled'][0]) => {
      if (expected_revision !== revision()) return stale
      if (name === 'files') saved.files = enabled
      return changed('mcp.servers', status)
    })
  }
  vi.stubGlobal('window', { odin })
  vi.stubGlobal('document', { activeElement: null, getElementById: () => null, querySelector: () => null })
  const { state, applyEvent } = await import('../../src/renderer/src/store')
  state.app = { ...state.app, link: 'ready', coreInstanceId: 'test' }
  state.view = 'settings'
  state.settingsSection = 'tools'
  page = mount((await import('../../src/renderer/src/views/Settings.vue')).default)
  await settle()
  await flip('settings-curated-browser.enabled', true)
})

afterEach(() => {
  release()
  page?.unmount()
  vi.unstubAllGlobals()
})

const input = (id: string) => page.root.findAll((node) => node.props.id === id)[0]!
async function flip(id: string, checked: boolean) {
  const control = input(id)
  expect(control.props.disabled).not.toBe(true)
  control.fire('change', { target: { checked } })
  await settle()
}
async function go(section: string) {
  page.root.findAll((node) => node.props['data-testid'] === `settings-section-${section}`)[0]!.fire('click')
  await settle()
}
async function saveTimeout(control: Host, seconds: string) {
  control.type(seconds)
  await settle()
  const save = page.root.button('Save timeouts')
  expect(save.props.disabled).not.toBe(true)
  save.fire('click')
  await settle()
}

it('accepts the first MCP switch after a tool switch queued behind the Browser save', async () => {
  await flip('tool-enable-parse_time', false)
  await go('mcp')
  release()
  await settle()
  expect(saved).toMatchObject({ browser: true, parseTime: false })
  expect(input('mcp-enabled-files').checked).toBe(true)
  await flip('mcp-enabled-files', false)
  expect.soft(saved.files).toBe(false)
  expect.soft(input('mcp-enabled-files').checked).toBe(false)
  expect(page.root.textContent()).not.toContain('changed elsewhere')
})

it('keeps the queued default timeout when Tools reopens and only the override is edited', async () => {
  const override = () => page.root.findAll((node) => node.props['aria-label'] === 'Seconds for tool 1')[0]!
  await saveTimeout(input('tool-timeout-default'), '120')
  await go('mcp')
  await go('tools')
  release()
  await settle()
  expect(saved.browser).toBe(true)
  expect(saved.timeouts).toEqual({ default_timeout: 120, overrides: { parse_time: 15 } })
  expect.soft(input('tool-timeout-default').value).toBe('120')
  await saveTimeout(override(), '22')
  expect(saved.timeouts).toEqual({ default_timeout: 120, overrides: { parse_time: 22 } })
  expect(input('tool-timeout-default').value).toBe('120')
  expect(override().value).toBe('22')
})
