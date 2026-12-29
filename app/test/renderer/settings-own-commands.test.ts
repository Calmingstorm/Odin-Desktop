// A tool switch, a time limit, a host, a personality or an outgoing webhook is saved by a method of its own, and moves
// the revision every other save is checked against. The open settings pages, with the real stores over a core that keeps
// the real one's rules: it announces a change before it answers the command, its answer says what the command itself
// changed, if anything, and it refuses a save made against an older revision.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ConfigField, Result, RevisionChange } from '../../src/shared/api'
import { flush, mount, type Host, type Mounted } from './component-host'

const REFUSED = { ok: false, error: { code: 'stale_binding', message: 'Settings changed', disposition: 'stale_binding' } } as const
const absent = async () => ({ ok: false, error: { code: 'capability_unavailable', message: 'not here', disposition: 'not_dispatched' } })

function field(path: string, value: boolean): ConfigField {
  return {
    path, label: path, description: '', type: 'boolean', enum: null, constraints: {}, default: false, nullable: false,
    sensitivity: 'public', apply_mode: 'live_read', apply_handler: null, restart_reason: null, activation_policy: null,
    consumers: [], save_effect: '', runtime_effect: null, desired: value, effective: value, configured: true,
    pending_restart: false, apply_state: 'applied'
  }
}

let mounted: Mounted | undefined
let core: {
  revision: number
  values: Record<string, boolean>
  webhooks: Array<{ id: string; name: string }>
  tested: number
  refused: number
  sent: string[]
  /** Releases the one command held by the test. */
  release?: () => void
  hold: boolean
  /** Runs once, right before the settings are read the next time. */
  beforeRead?: () => Promise<void>
}

const revision = () => `rev-${core.revision}`

/** Without an event: the settings file was edited. */
async function changed(paths: string[], announced = true): Promise<RevisionChange> {
  const previous_rev = revision()
  core.revision += 1
  const change = { previous_rev, rev: revision() }
  if (!announced) return change
  const { applyEvent } = await import('../../src/renderer/src/store')
  applyEvent({ type: 'settings.changed', seq: core.revision, cursor: String(core.revision), at: '',
    entity: { kind: 'settings', id: 'test' }, payload: { rev: change.rev, paths, restart_required: false } })
  return change
}

beforeEach(async () => {
  vi.resetModules()
  core = { revision: 1, values: { 'browser.enabled': false, 'learning.enabled': false, 'tools.streaming.enabled': false }, webhooks: [], tested: 0, refused: 0, sent: [], hold: false }
  const tools = { tools: [{ name: 'parse_time', description: 'Reads a time', enabled: true, state: 'available', input_schema: {} }],
    global_enabled: true, disabled_count: 0 }
  const timeouts = { default_timeout: 300, overrides: {} }
  const personality = { preset: 'odin', effective: { name: 'Odin' }, presets: [] }
  const own = (paths: string[], result: unknown, same = false) => async () => {
    if (core.hold) {
      core.hold = false
      await new Promise<void>((resolve) => { core.release = resolve })
    }
    return { ok: true, result, ...(same ? {} : { settings_change: await changed(paths) }) }
  }
  const bound = async <T>(params: { expected_revision: string }, run: () => Promise<T>): Promise<T | typeof REFUSED> => {
    if (params.expected_revision === revision()) return run()
    core.refused += 1
    return REFUSED
  }
  const odin: Record<string, unknown> = {
    settingsSchema: async () => {
      const { beforeRead } = core
      core.beforeRead = undefined
      await beforeRead?.()
      return { ok: true, result: {
        schema_version: 1, revision: revision(), fields: Object.entries(core.values).map(([path, value]) => field(path, value)),
        status: { counts: {}, desired_revision: revision(), effective_revision: revision() }, image_models: {}, image_models_revision: 'i'
      } }
    },
    settingsSet: (params: { expected_revision: string; changes: Array<{ path: string; value: boolean }> }): Promise<Result<unknown>> => {
      core.sent.push(`${params.changes[0]!.path} at ${params.expected_revision}`)
      return bound(params, async () => {
        const [change] = params.changes
        core.values[change!.path] = change!.value
        const settings_change = await changed([change!.path])
        return { ok: true, result: { revision: revision(), fields: [field(change!.path, change!.value)] }, settings_change }
      })
    },
    toolsList: async () => ({ ok: true, result: tools }),
    toolsTimeoutsGet: async () => ({ ok: true, result: timeouts }),
    toolsSetEnabled: ({ name, enabled }: { name: string; enabled: boolean }) => {
      core.sent.push(`${name} ${enabled}`)
      return own(['tools.disabled_tools'], { ...tools, tools: tools.tools.map((tool) => ({ ...tool, enabled })) })()
    },
    toolsTimeoutsSet: ({ default_timeout }: { default_timeout: number }) => {
      core.sent.push(`timeout ${default_timeout}`)
      return own(['tools.tool_timeouts'], { ...timeouts, default_timeout }, default_timeout === timeouts.default_timeout)()
    },
    personalityGet: async () => ({ ok: true, result: personality }),
    personalitySet: own(['personality.preset'], { status: 'saved', preset: 'odin' }),
    personalityPresetsSave: own(['personality.custom_presets'], { name: 'calm' }),
    personalityPresetsDelete: own(['personality.custom_presets'], {}),
    hostsList: async () => ({ ok: true, result: { hosts: [], default_host: 'localhost', allow_host_tofu: false } }),
    hostsPublicKey: async () => ({ ok: true, result: {} }),
    hostsSettings: own(['tools.allow_host_tofu'], { default_host: 'localhost', configured_default_host: 'localhost' }),
    outboundWebhooksList: async () => ({ ok: true, result: {
      webhook_count: core.webhooks.length, enabled_count: core.webhooks.length, scrub_secrets: true, rate_limit_seconds: 2, stats: {},
      webhooks: core.webhooks.map((row) => ({ ...row, url: 'https://example.com/events', has_secret: false, events: [], enabled: true, scrub_secrets: true, verify_ssl: true, created_at: '' }))
    } }),
    outboundWebhooksSave: (params: { expected_revision: string; id?: string; name?: string }) => bound(params, async () => {
      const row = core.webhooks.find(({ id }) => id === params.id) ?? { id: 'hook-1', name: '' }
      if (!params.id) core.webhooks.push(row)
      row.name = params.name ?? row.name
      return own(['outbound_webhooks.targets'], row)()
    }),
    outboundWebhooksTest: (params: { expected_revision: string }) => bound(params, async () => {
      core.tested += 1
      return { ok: true, result: { webhook_id: 'hook-1', webhook_name: 'Ops', event_type: 'custom', status_code: 204, success: true, attempt: 1, latency_ms: 5, timestamp: '' } }
    })
  }
  vi.stubGlobal('window', { odin: new Proxy(odin, { get: (target, name: string) => target[name] ?? absent }) })
  vi.stubGlobal('document', { activeElement: null, getElementById: () => null, querySelector: () => null })
  const { state } = await import('../../src/renderer/src/store')
  state.app = { ...state.app, link: 'ready', coreInstanceId: 'core-1' }
  state.view = 'settings'
})

afterEach(() => { mounted?.unmount(); mounted = undefined; vi.unstubAllGlobals() })

async function settle(): Promise<void> { for (let turn = 0; turn < 8; turn += 1) await flush() }
async function open(section: 'tools' | 'data'): Promise<void> {
  const { state } = await import('../../src/renderer/src/store')
  state.settingsSection = section
  mounted ??= mount((await import('../../src/renderer/src/views/Settings.vue')).default)
  await settle()
}
const control = (id: string): Host => mounted!.root.findAll((host) => host.props.id === id)[0]!
async function flip(id: string, checked: boolean): Promise<void> {
  control(id).fire('change', { target: { checked } })
  await settle()
}

describe('a setting saved after a command of its own kind changed another one', () => {
  it('is accepted at once on the same page after a tool switch', async () => {
    await open('tools')
    await flip('tool-enable-parse_time', false)
    await flip('settings-curated-browser.enabled', true)
    expect(core.refused).toBe(0)
    expect(core.values['browser.enabled']).toBe(true)
    expect(control('settings-curated-browser.enabled').props.checked).toBe(true)
  })

  it.each([
    ['a time limit', async () => (await import('../../src/renderer/src/stores/management')).saveTimeouts({ default_timeout: 120 })],
    ['a personality', async () => (await import('../../src/renderer/src/stores/state')).savePersonality({ preset: 'odin' })],
    ['a saved preset', async () => (await import('../../src/renderer/src/stores/state')).savePreset({ name: 'calm', voice: 'Calm' })],
    ['a deleted preset', async () => (await import('../../src/renderer/src/stores/state')).deletePreset('calm')],
    ['a host setting', async () => (await import('../../src/renderer/src/stores/hosts')).saveHostSettings({ allow_host_tofu: true })]
  ])('is accepted at once after %s', async (_name, command) => {
    await open('data')
    expect(await command()).toBe(true)
    await flip('settings-curated-learning.enabled', true)
    expect(core.refused).toBe(0)
    expect(core.values['learning.enabled']).toBe(true)
  })

  it('waits for a tool switch that is still being saved', async () => {
    await open('tools')
    core.hold = true
    await flip('tool-enable-parse_time', false)
    await flip('settings-curated-browser.enabled', true)
    expect(core.values['browser.enabled']).toBe(false)
    core.release!()
    await settle()
    expect(core.refused).toBe(0)
    expect(core.values['browser.enabled']).toBe(true)
  })

  it('keeps its place behind the saves under way when such a command fails outright', async () => {
    await open('tools')
    const { aheadOfSaves, saveField, settings } = await import('../../src/renderer/src/stores/settings')
    const [browser, learning] = settings.meta!.fields
    const first = saveField(browser!, true)
    await expect(aheadOfSaves(() => Promise.reject(new Error('gone')))).rejects.toThrow('gone')
    expect(await Promise.all([first, saveField(learning!, true)])).toEqual([true, true])
    expect(core.refused).toBe(0)
  })

  it('is accepted at once when a second tool was switched before the settings were read again', async () => {
    await open('tools')
    const { aheadOfSaves } = await import('../../src/renderer/src/stores/settings')
    core.beforeRead = async () => {
      await aheadOfSaves(async () => ({ ok: true, result: null, settings_change: await changed(['tools.disabled_tools']) }))
    }
    await flip('tool-enable-parse_time', false)
    await flip('settings-curated-browser.enabled', true)
    expect(core.revision).toBe(4)
    expect(core.refused).toBe(0)
    expect(core.values['browser.enabled']).toBe(true)
  })

  const elsewhere = async (): Promise<void> => { await changed(['browser.enabled']) }
  const flipTool = (): Promise<void> => flip('tool-enable-parse_time', false)
  const timeLimit = async (seconds = 300): Promise<boolean> => (await import('../../src/renderer/src/stores/management')).saveTimeouts({ default_timeout: seconds })

  it.each([
    { seconds: 300, external: false },
    { seconds: 120, external: false },
    { seconds: 300, external: true },
    { seconds: 120, external: true }
  ])('keeps click order while Save timeouts is pending ($seconds seconds, external change: $external)', async ({ seconds, external }) => {
    await open('tools')
    core.hold = true
    if (seconds !== 300) control('tool-timeout-default').type(String(seconds))
    mounted!.root.button('Save timeouts').fire('click')
    await flip('settings-curated-tools.streaming.enabled', true)
    await flipTool()
    expect(core.sent).toEqual([`timeout ${seconds}`])
    if (external) await elsewhere()
    core.release!()
    await settle()

    const expected = seconds === 300 || external ? 'rev-1' : 'rev-2'
    expect(core.sent).toEqual([`timeout ${seconds}`, `tools.streaming.enabled at ${expected}`, 'parse_time false'])
    expect(core.values['tools.streaming.enabled']).toBe(!external)
    expect(control('tool-enable-parse_time').checked).toBe(false)
    if (external) {
      expect(mounted!.root.textContent()).toContain('Settings changed elsewhere, so they were reloaded.')
      await flip('settings-curated-tools.streaming.enabled', true)
      expect(core.values['tools.streaming.enabled']).toBe(true)
    }
    expect(core.refused).toBe(external ? 1 : 0)
    expect(control('settings-curated-tools.streaming.enabled').checked).toBe(true)
  })

  it('dispatches independent commands together after the save, even if the inventory was read while they waited', async () => {
    await open('tools')
    const { settingsCommand } = await import('../../src/renderer/src/stores/settings')
    const { loadTools } = await import('../../src/renderer/src/stores/management')
    let release!: () => void
    const saving = settingsCommand(() => new Promise<Result<null>>((resolve) => { release = () => resolve({ ok: true, result: null }) }))
    core.hold = true
    mounted!.root.button('Save timeouts').fire('click')
    await flipTool()
    await loadTools()
    expect(core.sent).toEqual([])
    release()
    await saving
    await settle()
    expect(core.sent).toEqual(['timeout 300', 'parse_time false'])
    expect(control('tool-enable-parse_time').checked).toBe(false)
    await flip('settings-curated-tools.streaming.enabled', true)
    expect(core.sent).toHaveLength(2)
    core.release!()
    await settle()
    expect(core.sent).toEqual(['timeout 300', 'parse_time false', 'tools.streaming.enabled at rev-2'])
    expect(core.values['tools.streaming.enabled']).toBe(true)
  })

  it('still sends a waiting tool switch once when the previous save fails', async () => {
    await open('tools')
    const { settingsCommand } = await import('../../src/renderer/src/stores/settings')
    let fail!: () => void
    const saving = settingsCommand(() => new Promise<Result<null>>((_resolve, reject) => {
      fail = () => reject(new Error('save failed'))
    }))
    await flipTool()
    expect(core.sent).toEqual([])
    fail()
    expect((await saving).ok).toBe(false)
    await settle()
    expect(core.sent).toEqual(['parse_time false'])
    expect(control('tool-enable-parse_time').checked).toBe(false)
  })

  it('never dispatches a waiting tool switch on a replacement core', async () => {
    await open('tools')
    const { state } = await import('../../src/renderer/src/store')
    core.hold = true
    mounted!.root.button('Save timeouts').fire('click')
    await flip('settings-curated-tools.streaming.enabled', true)
    await flipTool()
    state.app.coreInstanceId = 'core-2'
    core.release!()
    await settle()
    expect(core.sent).toEqual(['timeout 300'])
    expect(mounted!.root.textContent()).toContain('Odin changed. Check the current settings, then try again.')
  })

  it.each([
    ['alone', elsewhere],
    ['before a tool switch', async () => { await elsewhere(); await flipTool() }],
    ['in the settings file, before a tool switch', async () => { await changed([], false); await flipTool() }],
    ['before a tool switch that is still being saved', async () => { await elsewhere(); core.hold = true; await flipTool() }],
    ['while a tool switch is being saved', async () => { core.hold = true; await flipTool(); await elsewhere() }],
    ['right after a tool switch', async () => { core.beforeRead = elsewhere; await flipTool() }],
    ['before a time limit is saved as it was', async () => { await elsewhere(); void timeLimit() }],
    ['while a time limit is saved as it was', async () => { core.hold = true; void timeLimit(); await elsewhere() }],
    ['while a time limit is being saved', async () => { core.hold = true; void timeLimit(120); await elsewhere() }]
  ])('is still refused once, and said so, after a change from elsewhere: %s', async (_name, change) => {
    await open('tools')
    await change()
    await flip('settings-curated-browser.enabled', true)
    core.release?.()
    await settle()
    expect(core.refused).toBe(1)
    expect(core.values['browser.enabled']).toBe(false)
    expect(mounted!.root.textContent()).toContain('Settings changed elsewhere, so they were reloaded.')
    await flip('settings-curated-browser.enabled', true)
    expect(core.values['browser.enabled']).toBe(true)
  })
})

it('an outgoing webhook can be tested and edited right after it was added', async () => {
  const { dialog } = await import('../../src/renderer/src/dialog')
  mounted = mount((await import('../../src/renderer/src/components/OutboundWebhooks.vue')).default)
  await settle()
  const page = mounted.setup as unknown as { draft: { name: string; url: string }; edit: (row?: unknown) => void; save: () => Promise<void>; snapshot: { webhooks: unknown[] } }
  page.edit()
  Object.assign(page.draft, { name: 'Ops', url: 'https://example.com/events' })
  await page.save()
  await settle()
  mounted.root.named('Test outbound webhook Ops').fire('click', {})
  await settle()
  dialog.current!.resolve(true)
  await settle()
  expect(core.tested).toBe(1)
  page.edit(page.snapshot.webhooks[0])
  page.draft.name = 'Operations'
  await page.save()
  await settle()
  expect(core.webhooks).toEqual([{ id: 'hook-1', name: 'Operations' }])
  expect(core.refused).toBe(0)
})

it('an outgoing webhook can be tested right after another setting was saved on its page', async () => {
  const { dialog } = await import('../../src/renderer/src/dialog')
  core.webhooks = [{ id: 'hook-1', name: 'Ops' }]
  mounted = mount((await import('../../src/renderer/src/components/OutboundWebhooks.vue')).default)
  await settle()
  const { saveField, settings } = await import('../../src/renderer/src/stores/settings')
  expect(await saveField(settings.meta!.fields[1]!, true)).toBe(true)
  await settle()
  mounted.root.named('Test outbound webhook Ops').fire('click', {})
  await settle()
  dialog.current!.resolve(true)
  await settle()
  expect(core.tested).toBe(1)
})
