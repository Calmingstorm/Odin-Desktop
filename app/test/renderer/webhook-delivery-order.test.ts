import { setImmediate as settle } from 'node:timers/promises'
import { expect, it, vi } from 'vitest'
import type { ManagementCalls } from '../../src/shared/api'
import { mount } from './component-host'

it('saves a tool switch while the confirmed webhook test is still in flight', async () => {
  let release!: () => void
  const pending = new Promise<void>((resolve) => { release = resolve })
  let enabled = true
  let revision = 'r1'
  const log: string[] = []
  const ok = (result: unknown) => ({ ok: true, result })
  const inventory = () => ({ global_enabled: true, disabled_count: enabled ? 0 : 1,
    tools: [{ name: 'parse_time', description: 'Read time', enabled, state: enabled ? 'available' : 'disabled', input_schema: {} }] })
  const methods = {
    settingsSchema: async () => ok({ revision, fields: [], schema_version: 1, status: { counts: {}, desired_revision: revision, effective_revision: null } }),
    schedulesList: async () => ok([]),
    outboundWebhooksList: async () => ok({ webhook_count: 1, enabled_count: 1, stats: {}, rate_limit_seconds: 2, scrub_secrets: true,
      webhooks: [{ id: 'hook-1', name: 'Ops', url: 'https://example.invalid/events', has_secret: false, events: [], enabled: true,
        scrub_secrets: true, verify_ssl: true, created_at: '' }] }),
    outboundWebhooksTest: async ({ id, expected_revision }: ManagementCalls['outboundWebhooksTest'][0]) => {
      if (expected_revision !== revision) return { ok: false, error: { code: 'stale_binding', message: 'Settings changed' } }
      log.push(`testing ${id} at ${revision}`)
      await pending
      log.push('delivered')
      return ok({ success: true, status_code: 204, attempt: 1, latency_ms: 5000 })
    },
    toolsList: async () => ok(inventory()),
    toolsTimeoutsGet: async () => ok({ default_timeout: 300, overrides: {} }),
    toolsSetEnabled: async ({ name, enabled: value }: ManagementCalls['toolsSetEnabled'][0]) => {
      const previous_rev = revision
      revision = 'r2'
      enabled = value
      log.push(`${name}=${enabled}`)
      return { ...ok(inventory()), settings_change: { previous_rev, rev: revision } }
    }
  }
  const absent = async () => ({ ok: false, error: { code: 'capability_unavailable', message: 'Not included' } })
  vi.stubGlobal('window', { odin: new Proxy(methods, { get: (target, key) => Reflect.get(target, key) ?? absent }) })
  vi.stubGlobal('document', { activeElement: null, getElementById: () => null, querySelector: () => null })
  const { state } = await import('../../src/renderer/src/store')
  const { dialog } = await import('../../src/renderer/src/dialog')
  state.app = { ...state.app, link: 'ready', coreInstanceId: 'test' }
  state.view = 'settings'
  state.settingsSection = 'work'
  const page = mount((await import('../../src/renderer/src/views/Settings.vue')).default)
  try {
    await settle()
    page.root.named('Test outbound webhook Ops').fire('click')
    await settle()
    dialog.current!.resolve(true)
    await settle()
    expect(log).toEqual(['testing hook-1 at r1'])
    page.root.findAll((node) => node.props['data-testid'] === 'settings-section-tools')[0]!.fire('click')
    await settle()
    const toggle = () => page.root.findAll((node) => node.props.id === 'tool-enable-parse_time')[0]!
    expect(toggle().checked).toBe(true)
    toggle().fire('change', { target: { checked: false } })
    await settle()
    expect(log).toEqual(['testing hook-1 at r1', 'parse_time=false'])
    expect(enabled).toBe(false)
    expect(toggle().props.disabled).not.toBe(true)
    release()
    await settle()
    expect(log).toEqual(['testing hook-1 at r1', 'parse_time=false', 'delivered'])
    expect(toggle().checked).toBe(false)
  } finally {
    release()
    await settle()
    page.unmount()
    vi.unstubAllGlobals()
  }
})
