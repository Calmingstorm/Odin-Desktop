// Test the popover wiring on Vue's object renderer. Chromium owns native dismissal and anchoring.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flush, mount, type Host } from './component-host'
import ChatStatus from '../../src/renderer/src/components/ChatStatus.vue'
import StatusBar from '../../src/renderer/src/components/StatusBar.vue'
import { state } from '../../src/renderer/src/store'
import { status } from '../../src/renderer/src/stores/status'

const measured = (value: number) => ({ value, kind: 'measured' as const })

function details(root: Host, id: string): Host {
  return root.findAll((host) => host.props.id === id)[0]!
}

describe('chat header status', () => {
  beforeEach(() => {
    vi.stubGlobal('window', { odin: {} })
    state.view = 'chat'
    state.activeId = null
    state.appearance = 'system'
    state.dark = true
    state.notice = ''
    state.app = { link: 'ready', coreInstanceId: 'core-1234567890', noTray: false, unreceipted: 0, cleanupWarning: null }
    state.views = {}
    status.epoch = state.recoveryEpoch
    status.coreError = status.usageError = ''
    status.usageUnavailable = false
    status.core = { phase: 'ready', core_instance_id: 'core-1234567890', version: '0.1.0', capabilities: [],
      model: { main: 'gpt-6.1-sol', effort: 'medium', provider: 'codex' }, providers: [{ name: 'codex', health: 'ok' }] }
    status.usage = { period: '7d', tokens: measured(2400), summary: '',
      context: { used: measured(30), budget: measured(100) },
      quota: [{ account: 'Primary', window: 'weekly', used_percent: measured(34), resets_at: null }] }
  })
  afterEach(() => vi.unstubAllGlobals())

  it('connects each compact trigger to its native popover and leaves model controls to the composer', async () => {
    const header = mount(ChatStatus)
    for (const [label, id] of [['Connected · Connection details', 'connection-details'], ['Usage', 'usage-details']] as const) {
      const trigger = header.root.named(label)
      expect(trigger.props).toMatchObject({ popovertarget: id, 'aria-expanded': false, 'aria-controls': id, 'aria-haspopup': 'dialog' })
      const panel = details(header.root, id)
      expect(panel.props).toMatchObject({ popover: 'auto', role: 'dialog', 'aria-labelledby': `${id}-title` })
      panel.fire('beforetoggle', { newState: 'open' }); await flush()
      expect(trigger.props['aria-expanded']).toBe(true)
      panel.fire('beforetoggle', { newState: 'closed' }); await flush()
      expect(trigger.props['aria-expanded']).toBe(false)
    }
    expect(details(header.root, 'connection-details').textContent()).toContain('gpt-6.1-sol')
    expect(header.root.findAll((n) => n.props['aria-controls'] === 'header-model-dialog' || n.props.role === 'switch')).toHaveLength(0)
    expect(header.root.named('Usage').textContent()).toBe('Usage')
    expect(header.root.named('Usage').props.title).toBe('Usage · Primary · Weekly limit: 66% left')
    expect(details(header.root, 'usage-details-title').textContent()).toBe('Usage')
    header.unmount()
  })

  it('omits empty quota slots but retains every reported window, even at zero', async () => {
    const empty = { account: 'Pro', window: 'secondary', used_percent: { kind: 'unknown' as const, value: null }, resets_at: null }
    status.usage!.quota = [{ ...empty, window: '10080m', used_percent: measured(23) }, empty]
    const header = mount(ChatStatus)
    const panel = details(header.root, 'usage-details')
    expect(panel.textContent()).toContain('Weekly limit')
    expect(panel.textContent()).not.toMatch(/secondary|5-hour|Unknown/)
    expect(header.root.named('Usage').props.title).toContain('77% left')
    status.usage!.quota = [{ ...empty, window: 'primary' }, { ...empty, window: '300m', used_percent: measured(0) },
      { ...empty, window: '10080m', used_percent: measured(100) }]
    await flush()
    expect(panel.textContent()).toContain('5-hour limit')
    expect(panel.textContent()).toContain('100% left')
    expect(panel.textContent()).not.toContain('primary')
    status.usage!.quota = [empty]
    await flush()
    expect(panel.textContent()).toContain('No quota reported.')
    expect(header.root.named('Usage').props.title).toBe('Usage')
    header.unmount()
  })

  it('saves the opposite effective theme and reports a refused change', async () => {
    const setAppearance = vi.fn().mockResolvedValueOnce({ ok: true, result: { appearance: 'light' } }).mockResolvedValueOnce({ ok: false })
    vi.stubGlobal('window', { odin: { setAppearance } })
    const header = mount(ChatStatus)
    await header.root.named('Switch to light theme').fire('click')
    expect(setAppearance).toHaveBeenCalledWith('light')
    expect(state.appearance).toBe('light')
    state.dark = false
    await flush()
    await header.root.named('Switch to dark theme').fire('click')
    expect(setAppearance).toHaveBeenLastCalledWith('dark')
    expect(state.appearance).toBe('light')
    expect(state.notice).toContain('Could not save')
    header.unmount()
  })

  it('announces link problems and clears stale facts while retaining report actions', async () => {
    const header = mount(ChatStatus)
    const link = header.root.findAll((host) => host.props.role === 'status')[0]!
    expect(link.textContent()).toBe('Connected')
    state.app = { ...state.app, link: 'reconnecting' }
    await flush()
    expect(link.textContent()).toBe('Reconnecting')
    expect(header.root.textContent()).not.toMatch(/gpt-6|2\.4K|Primary/)
    expect(header.root.button('Full /usage report')).toBeDefined()
    expect(header.root.button('Status')).toBeDefined()
    state.app = { ...state.app, link: 'reconnecting', linkProblem: 'Could not authenticate Odin\'s core: engine proof refused.' }
    await flush()
    expect(link.textContent()).toBe('Could not authenticate Odin\'s core: engine proof refused.')
    expect(details(header.root, 'connection-details').textContent()).toContain('engine proof refused.')
    state.app = { ...state.app, link: 'ready' }
    await flush()
    expect(link.textContent()).toBe('Connected')
    header.unmount()
  })

  it('omits unavailable context, retaining real zero quota and zero tokens', async () => {
    status.usage = { period: '24h', tokens: measured(0), summary: '',
      context: { used: { value: null, kind: 'unknown' }, budget: { value: null, kind: 'unknown' } },
      quota: [{ account: 'Primary', window: 'weekly', used_percent: measured(0), resets_at: null }] }
    const header = mount(ChatStatus)
    await flush()
    const panel = details(header.root, 'usage-details')
    expect(panel.textContent()).toContain('0% used · measured')
    expect(panel.textContent()).toContain('0 tokens · measured')
    expect(panel.textContent()).not.toMatch(/Context|doesn't know/)
    expect(panel.textContent()).toContain('Profile · 24h')
    status.usage!.context.used = measured(50)
    await flush()
    expect(panel.textContent()).not.toContain('Context')
    status.usage!.context.budget = measured(0)
    await flush()
    expect(panel.textContent()).not.toContain('Context')
    status.usage!.context.budget = { value: 200, kind: 'estimated' }
    await flush()
    expect(panel.textContent()).toContain('~25%')
    expect(panel.textContent()).toContain('50 of ~200 tokens · estimated')
    header.unmount()
  })

  it('shows independent In/Out counts alongside the total without inferring missing readings', async () => {
    const header = mount(ChatStatus)
    const panel = details(header.root, 'usage-details')
    expect(panel.textContent()).toContain('2.4K tokens')
    expect(panel.textContent()).not.toMatch(/Input|Output/)
    status.usage!.input_tokens = { value: 2400, kind: 'estimated' }
    status.usage!.output_tokens = measured(0)
    status.usage!.tokens = { value: 2400, kind: 'estimated' }
    await flush()
    expect(panel.textContent()).toContain('~2.4K tokens · estimated')
    expect(panel.textContent()).toContain('Input ~2.4K')
    expect(panel.textContent()).toContain('Output 0')
    status.usage!.tokens = status.usage!.input_tokens = { value: null, kind: 'unknown' }
    await flush()
    expect(panel.textContent()).toContain('Output 0')
    expect(panel.textContent()).not.toMatch(/Input|2.4K|doesn't know/)
    header.unmount()
  })

  it('retains actual zero context, estimates and unknown labels without inventing values', async () => {
    status.usage!.context.used = measured(0)
    status.usage!.tokens = { value: 20, kind: 'estimated' }
    status.usage!.quota[0]!.used_percent = { value: null, kind: 'unknown' }
    const header = mount(ChatStatus)
    await flush()
    const panel = details(header.root, 'usage-details')
    expect(panel.textContent()).toContain('0 of 100 tokens')
    expect(panel.textContent()).toContain('~20 tokens · estimated')
    expect(panel.textContent()).toContain('Unknown')
    expect(header.root.named('Usage').find('circle')).toBeUndefined()
    status.usage!.quota.push({ account: 'Second', window: '300m', used_percent: { kind: 'estimated', value: 81 }, resets_at: null })
    await flush()
    expect(panel.textContent()).toContain('Second · 5-hour limit')
    expect(panel.textContent()).toContain('~19% left')
    expect(panel.textContent()).toContain('~81% used')
    header.unmount()
  })

  it('epoch or core-instance mismatch hides stale header facts and provider warnings', async () => {
    status.core!.providers = [{ name: 'codex', health: 'degraded' }]
    status.epoch = state.recoveryEpoch - 1
    const header = mount(ChatStatus)
    const bar = mount(StatusBar)
    await flush()
    expect(header.root.textContent()).not.toMatch(/gpt-6|2\.4K|Primary/)
    expect(bar.root.textContent()).not.toMatch(/codex/i)
    status.epoch = state.recoveryEpoch
    status.core!.core_instance_id = 'older-core'
    await flush()
    expect(header.root.textContent()).not.toContain('gpt-6.1-sol')
    expect(header.root.textContent()).toContain('2.4K tokens')
    expect(bar.root.textContent()).not.toMatch(/codex/i)
    header.unmount()
    bar.unmount()
  })

  it('shows only actionable provider problems and retains uncertainty plus report navigation', async () => {
    status.core!.providers = ['ok', 'unknown', 'disabled', 'degraded', 'unavailable'].map((health) => ({ name: health === 'unavailable' ? 'codex' : health, health }))
    state.app.unreceipted = 2
    state.app.cleanupWarning = { id: 'notice' } as NonNullable<typeof state.app.cleanupWarning>
    state.views = { chat: { unresolved: [{ unknown_effects: 3 }] } as NonNullable<typeof state.views[string]> }
    const bar = mount(StatusBar)
    await flush()
    expect(bar.root.findAll((node) => node.tag === 'button' && String(node.props.class).includes('provider')).map((n) => n.textContent())).toEqual(['Degraded degraded', 'Codex unavailable'])
    const trigger = bar.root.named('2 awaiting receipt +4 · Connection details')
    expect(trigger.textContent()).toContain('2 awaiting receipt')
    expect(trigger.textContent()).toContain('+4')
    expect(trigger.textContent()).not.toContain('Connected')
    expect(trigger.findAll(n => n.props.class === 'link-text')[0]!.props.title).toContain('Codex unavailable')
    expect(bar.root.textContent()).toContain('2 awaiting receipt')
    expect(bar.root.textContent()).toContain('3 actions with unknown outcomes')
    expect(bar.root.textContent()).toContain('Cleanup needs attention')
    expect(bar.root.textContent()).not.toContain('Start at login')
    bar.root.button('Codex unavailable').fire('click')
    expect([state.view, state.settingsSection]).toEqual(['settings', 'models'])
    bar.unmount()
  })

  it('warns about a provider nobody set up only while no other provider answers', async () => {
    status.core!.providers = [{ name: 'codex', health: 'unavailable' }, { name: 'ollama', health: 'ok' }, { name: 'compat', health: 'disabled' }]
    status.core!.model = { main: 'qwen3:8b', effort: 'medium', provider: 'ollama' }
    const bar = mount(StatusBar)
    const trigger = bar.root.named('Connected · Connection details')
    expect(trigger.props.class).not.toContain('has-warning')
    expect(bar.root.findAll(n => n.props.role === 'status')[0]!.textContent()).toBe('Connected')
    expect(details(bar.root, 'connection-details').textContent()).toContain('Codex unavailable')
    for (const [provider, providers, headline] of [
      ['ollama', [{ name: 'codex', health: 'degraded' }], 'Codex degraded'],
      ['codex', [{ name: 'ollama', health: 'unavailable', unusable: true }], 'Ollama unavailable'],
      ['compat', [{ name: 'compat', health: 'unavailable' }, { name: 'codex', health: 'unavailable' }], 'OpenAI-compatible unavailable'],
      ['', [{ name: 'codex', health: 'unavailable' }], 'Codex unavailable']
    ] as const) {
      status.core!.model = { main: 'any', effort: 'medium', provider }
      status.core!.providers = [...providers]
      await flush()
      expect(trigger.props['aria-label']).toBe(`${headline} · Connection details`)
    }
    bar.unmount()
  })

  it('keeps unknown outcomes visible without repeating the active chat announcement', async () => {
    state.activeId = 'chat'
    state.views = { chat: { unresolved: [{ unknown_effects: 7 }] } as NonNullable<typeof state.views[string]> }
    const bar = mount(StatusBar)
    const button = bar.root.named('7 actions with unknown outcomes · Connection details')
    expect(button.textContent()).toContain('7 actions with unknown outcomes')
    const live = bar.root.findAll(n => n.props.role === 'status')[0]!
    expect(live.textContent()).not.toContain('unknown outcome')
    expect(details(bar.root, 'connection-details').textContent()).toContain('7 actions with unknown outcomes')
    state.activeId = null
    await flush()
    expect(live.textContent()).toContain('7 actions with unknown outcomes')
    state.views = {}
    await flush()
    expect(button.textContent()).toBe('Connected')
    bar.unmount()
  })

  it('shows the first warning and a compact sign, keeping all details in one live region', async () => {
    status.core!.phase = 'starting'
    state.app.cleanupWarning = { id: 'notice', at: '', records: [] }
    status.core!.providers = [{ name: 'ollama', health: 'error' }]
    const bar = mount(StatusBar)
    const button = bar.root.named('Odin is starting +2 · Connection details')
    expect(button.props.class).toContain('has-warning')
    expect(button.findAll(n => n.props.class === 'attention')[0]!.props['aria-hidden']).toBe('true')
    expect(button.findAll(n => n.props.class === 'led')).toHaveLength(0)
    expect(bar.root.findAll(n => n.props.role === 'status').map(n => n.textContent())).toEqual([
      'Connected · Odin is starting · Cleanup needs attention · Ollama error'
    ])
    status.core!.phase = 'ready'
    await flush()
    expect(button.textContent()).toContain('Cleanup needs attention')
    state.app.cleanupWarning = null
    await flush()
    expect(button.textContent()).toContain('Ollama error')
    expect(button.textContent()).not.toContain('+')
    state.app.unreceipted = 1
    state.app.link = 'reconnecting'
    await flush()
    expect(button.props['aria-label']).toBe('Reconnecting +1 · Connection details')
    expect(button.textContent()).not.toMatch(/ollama/i)
    bar.unmount()
  })

  it('retains current independent zero usage when core status fails', async () => {
    status.core = null
    status.coreError = 'Status could not be read'
    status.usage = { period: '24h', tokens: measured(0), summary: '',
      context: { used: { value: null, kind: 'unknown' }, budget: { value: null, kind: 'unknown' } },
      quota: [{ account: 'Primary', window: 'week', used_percent: measured(0), resets_at: null }] }
    const header = mount(ChatStatus)
    await flush()
    expect(header.root.textContent()).toContain('Status could not be read')
    expect(header.root.textContent()).toContain('0% used')
    expect(header.root.textContent()).toContain('0 tokens · measured')
    status.usage = null
    status.usageError = 'Usage read failed'
    await flush()
    expect(details(header.root, 'usage-details').textContent()).toContain('Usage read failed')
    status.epoch = state.recoveryEpoch - 1
    await flush()
    expect(header.root.textContent()).not.toMatch(/Usage read failed|Status could not be read/)
    header.unmount()
  })
  it('names a limit it does not know as Odin reported it, and says when the theme was not saved', async () => {
    status.usage!.quota = [{ account: 'Pro', window: 'monthly credits', used_percent: measured(10), resets_at: null }]
    const setAppearance = vi.fn().mockRejectedValueOnce(new Error('closed')).mockResolvedValueOnce({ ok: false, error: { code: 'internal', message: 'no' } })
    vi.stubGlobal('window', { odin: { setAppearance } })
    const header = mount(ChatStatus)
    expect(details(header.root, 'usage-details').textContent()).toContain('monthly credits')
    for (let tries = 1; tries <= 2; tries++) {
      state.notice = ''
      header.root.named('Switch to light theme').fire('click'); await flush()
      expect(setAppearance).toHaveBeenCalledTimes(tries)
      expect(state.notice).toBe('Could not save the theme.')
      expect(state.appearance).toBe('system')
    }
    header.unmount()
  })
})
