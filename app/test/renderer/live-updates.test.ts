// Progress notes and the Settings → General switch on real components and stores with a fake bridge.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ConfigField, ConfigMeta, Result } from '../../src/shared/api'
import { flush, mount, type Host } from './component-host'

// As in message-presentation.test.ts: markdown sanitizing needs a DOM, which this renderer does not have.
vi.mock('../../src/renderer/src/markdown', () => ({ renderMarkdown: (text: string) => `<p>${text}</p>` }))

function field(path: string, extra: Partial<ConfigField> = {}): ConfigField {
  return {
    path, label: path, description: '', type: 'boolean', enum: null, constraints: {}, default: false, nullable: false,
    sensitivity: 'public', apply_mode: 'live_read', apply_handler: null, restart_reason: null, activation_policy: null,
    consumers: [], save_effect: '', runtime_effect: null, desired: false, effective: false, configured: false,
    pending_restart: false, apply_state: 'applied', ...extra
  }
}

let meta: ConfigMeta
let sets: Array<Record<string, unknown>>
let setAnswer: (params: Record<string, unknown>) => Result<{ revision: string; fields: ConfigField[] }>
const mounted: Array<{ unmount: () => void }> = []

beforeEach(async () => {
  vi.resetModules()
  sets = []
  meta = {
    schema_version: 1, revision: 'rev-1', fields: [field('live_updates')],
    status: { counts: {}, desired_revision: 'rev-1', effective_revision: null },
    image_models: {
      image_model: { effective: 'gpt-image-2.5-flare', default: 'gpt-image-2.5-flare', status: 'follow' },
      outer_model: { effective: 'gpt-6-astra', default: 'gpt-6-astra', status: 'follow' }
    },
    image_models_revision: 'img-1'
  } as ConfigMeta
  setAnswer = (params) => ({
    ok: true,
    result: { revision: 'rev-2', fields: [field('live_updates', {
      desired: (params.changes as Array<{ value: unknown }>)[0]!.value,
      effective: (params.changes as Array<{ value: unknown }>)[0]!.value })] }
  })
  vi.stubGlobal('window', {
    odin: {
      settingsSchema: async () => ({ ok: true, result: structuredClone(meta) }),
      settingsSet: async (params: Record<string, unknown>) => { sets.push(params); return setAnswer(params) }
    }
  })
})

afterEach(() => {
  for (const item of mounted.splice(0)) item.unmount()
  vi.unstubAllGlobals()
})

async function header(): Promise<Host> {
  const { state } = await import('../../src/renderer/src/store')
  state.app = { ...state.app, link: 'ready', coreInstanceId: 'core-1' }
  const LiveUpdatesSwitch = (await import('../../src/renderer/src/components/LiveUpdatesSwitch.vue')).default
  const result = mount(LiveUpdatesSwitch)
  mounted.push(result)
  await flush()
  return result.root
}

describe('the live-updates preference', () => {
  it('uses the new revision on the first click after returning to General from Tools', async () => {
    const { state, applyEvent } = await import('../../src/renderer/src/store')
    const { loadSettings } = await import('../../src/renderer/src/stores/settings')
    const { setToolEnabled } = await import('../../src/renderer/src/stores/management')
    state.app = { ...state.app, link: 'ready', coreInstanceId: 'core-1' }
    state.view = 'settings'
    state.settingsSection = 'tools'
    await loadSettings()
    // tools.set_enabled returns the inventory, not an updated settings schema.
    Object.assign(window.odin, { toolsSetEnabled: async () => {
      meta.revision = 'rev-tools'
      applyEvent({ type: 'settings.changed', seq: 1, cursor: '1', at: '', entity: { kind: 'settings', id: 'test' },
        payload: { rev: meta.revision, paths: ['tools.disabled_tools'], restart_required: false } })
      return { ok: true, result: { tools: [], global_enabled: true, disabled_count: 1 } }
    } })
    await setToolEnabled('parse_time', false)
    state.settingsSection = 'general'
    const component = (await import('../../src/renderer/src/views/settings/General.vue')).default
    const view = mount(component)
    mounted.push(view)
    await flush()
    const input = view.root.findAll((node) => node.props['aria-label'] === 'Live updates')[0]!
    expect(input.props.disabled).toBe(false)
    input.fire('change', { target: { checked: true } })
    await flush()
    expect(sets).toEqual([{ expected_revision: 'rev-tools', changes: [{ path: 'live_updates', value: true }] }])
  })

  it.each(['reconnect', 'settings.changed'])('hides the old value until the core answers after %s', async (cause) => {
    const root = await header()
    const { state, applyEvent } = await import('../../src/renderer/src/store')
    expect(root.find('input')!.checked).toBe(false)
    let release!: () => void
    const waiting = new Promise<void>((resolve) => { release = resolve })
    window.odin.settingsSchema = async () => {
      await waiting
      return { ok: true, result: { ...meta, revision: 'rev-new', fields: [field('live_updates', { desired: true, effective: true })] } }
    }
    if (cause === 'reconnect') {
      state.app.link = 'reconnecting'
      state.recoveryEpoch++
      await flush()
      state.app = { ...state.app, link: 'ready', coreInstanceId: 'core-2' }
    } else {
      applyEvent({ type: 'settings.changed', seq: 2, cursor: '2', at: '', entity: { kind: 'settings', id: 'test' },
        payload: { rev: 'rev-new', paths: ['live_updates'], restart_required: false } })
    }
    await flush()
    expect(root.find('input')?.checked).toBeUndefined()
    release()
    await flush()
    expect(root.find('input')!.checked).toBe(true)
    expect(sets).toEqual([])
  })

  it('keeps a current schema and ignores a change event already covered by it', async () => {
    const { state, applyEvent } = await import('../../src/renderer/src/store')
    const { loadSettings } = await import('../../src/renderer/src/stores/settings')
    state.app = { ...state.app, link: 'ready', coreInstanceId: 'core-1' }
    await loadSettings()
    const read = vi.spyOn(window.odin, 'settingsSchema')
    const root = await header()
    applyEvent({ type: 'settings.changed', seq: 1, cursor: '1', at: '', entity: { kind: 'settings', id: 'test' },
      payload: { rev: meta.revision, paths: ['live_updates'], restart_required: false } })
    await flush()
    expect(root.find('input')!.checked).toBe(false)
    expect(read).not.toHaveBeenCalled()
  })

  it('ignores a second change until the first save settles', async () => {
    const root = await header()
    let release!: () => void
    const waiting = new Promise<void>((resolve) => { release = resolve })
    const save = window.odin.settingsSet
    window.odin.settingsSet = async (params) => { await waiting; return save(params) }
    const input = root.find('input')!
    input.fire('change', { target: { checked: true } })
    await flush()
    expect(input.props.disabled).toBe(true)
    input.fire('change', { target: { checked: false } })
    release()
    await flush()
    expect(sets).toHaveLength(1)
    expect(root.find('input')!.checked).toBe(true)
  })

  it('shows the saved value as a labelled switch', async () => {
    const root = await header()
    const input = root.find('input')!
    expect(input.props).toMatchObject({ type: 'checkbox', role: 'switch', 'aria-label': 'Live updates', checked: false })
    expect(root.textContent()).toContain('Live updates')
  })

  it('saves a change through settings.set with the current revision', async () => {
    const root = await header()
    root.find('input')!.fire('change', { target: { checked: true } })
    await flush()
    await flush()
    expect(sets).toEqual([{ expected_revision: 'rev-1', changes: [{ path: 'live_updates', value: true }] }])
    expect(root.find('input')!.props.checked).toBe(true)
  })

  it('goes back to the saved value and says so when a save is refused', async () => {
    setAnswer = () => ({ ok: false, error: { code: 'write_failed', message: 'Disk is read-only', disposition: 'not_dispatched' } })
    const root = await header()
    root.find('input')!.fire('change', { target: { checked: true } })
    await flush()
    await flush()
    expect(root.find('input')!.props.checked).toBe(false)
    expect(root.textContent()).toContain('Live updates not changed: Disk is read-only')
  })

  it('does not claim that nothing changed when the outcome of a save is unknown', async () => {
    setAnswer = () => ({ ok: false, error: { code: 'no_receipt', message: 'No answer arrived.', disposition: 'outcome_unknown' } })
    const root = await header()
    root.find('input')!.fire('change', { target: { checked: true } })
    await flush()
    await flush()
    expect(root.textContent()).toContain('Live updates: the change may not have been saved. No answer arrived.')
    expect(root.textContent()).not.toContain('not changed')
  })

  it('keeps saying that nothing changed when only the save of another setting ends unknown', async () => {
    meta.fields.push(field('learning.enabled'))
    setAnswer = (params) => ({ ok: false, error: JSON.stringify(params).includes('live_updates')
      ? { code: 'bad_request', message: 'Refused.', disposition: 'not_dispatched' }
      : { code: 'no_receipt', message: 'No answer arrived.', disposition: 'outcome_unknown' } })
    const root = await header()
    root.find('input')!.fire('change', { target: { checked: true } })
    await flush()
    await flush()
    const { saveField, settings } = await import('../../src/renderer/src/stores/settings')
    expect(await saveField(settings.meta!.fields[1]!, true)).toBe(false)
    await flush()
    expect(settings.unknownSave).toBe(true)
    expect(root.textContent()).toContain('Live updates not changed: Refused.')
  })

  it('renders nothing until the setting exists', async () => {
    meta = { ...meta, fields: [] }
    const root = await header()
    expect(root.find('input')).toBeUndefined()
  })
})

describe('a live-update note', () => {
  it('supports a fixed caption, stable selection and a star with no visual caption', async () => {
    const storage = { getItem: vi.fn(() => null), setItem: vi.fn() }
    Object.assign(window, { localStorage: storage })
    const { workingCaption, saveCaptions } = await import('../../src/renderer/src/activity-preferences')
    expect(saveCaptions('My line')).toBe(true)
    expect(workingCaption('r1')).toBe('My line')
    saveCaptions('First\nSecond')
    expect(['First', 'Second']).toContain(workingCaption('r1'))
    expect(workingCaption('r1')).toBe(workingCaption('r1'))
    saveCaptions('  \n ')
    expect(workingCaption('r1')).toBe('')
  })
  it('folds a live preview back into the same disclosure when the request ends', async () => {
    const { defineComponent, h, ref } = await import('vue')
    const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
    const message = { id: 'm2', role: 'update' as const, request_id: 'r', text: 'Reading the logs', created_at: '2026-12-14T19:00:00Z' }
    const running = ref(true)
    const view = mount(defineComponent({ setup: () => () => h(component, {
      entries: [], items: [{ kind: 'update' as const, message }], requestId: 'r', conversationId: 'c1', live: running.value
    }) }))
    mounted.push(view)
    expect(view.root.find('article')?.props.id).toBe('m-m2')
    expect(view.root.find('ul')).toBeUndefined()
    running.value = false
    await flush()
    expect(view.root.find('article')).toBeUndefined()
    view.root.find('button')!.fire('click'); await flush()
    expect(view.root.find('ul')?.find('article')?.props.id).toBe('m-m2')
  })

  it('previews notes only during the turn, without duplicating them in the opened list', async () => {
    const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
    const message = { id: 'm1', role: 'update', request_id: 'r', text: 'Checking files', created_at: '2026-12-14T19:00:00Z' }
    const entries = ['a', 'b'].map((invocation_id) => ({ invocation_id, tool: 'read_file', summary: 'Read a file' }))
    const items = [{ kind: 'call', call: entries[0] }, { kind: 'update', message }, { kind: 'call', call: entries[1] }]
    for (const live of [true, false]) {
      const view = mount(component, { entries, items, live, requestId: 'r', conversationId: 'c1' })
      mounted.push(view)
      expect(view.root.findAll(n => n.tag === 'article')).toHaveLength(live ? 1 : 0)
      view.root.find('button')!.fire('click'); await flush()
      expect(view.root.findAll(n => n.tag === 'article')).toHaveLength(1)
      expect(view.root.findAll((n) => n.tag === 'li').map((n) => n.props.class)).toEqual([
        live ? 'tool running' : 'tool stopped', 'activity-update', live ? 'tool running' : 'tool stopped'
      ])
      view.root.find('button')!.fire('click'); await flush()
      expect(view.root.findAll(n => n.tag === 'article')).toHaveLength(live ? 1 : 0)
      const { revealUpdates } = await import('../../src/renderer/src/activity-preferences')
      revealUpdates.value = false; await flush()
      expect(view.root.find('article')).toBeUndefined()
      revealUpdates.value = true; await flush()
    }
    const hit = mount(component, { entries, items, requestId: 'r', conversationId: 'c1', highlightId: 'm1' })
    mounted.push(hit); await flush()
    expect(hit.root.find('article')?.props.id).toBe('m-m1')
  })

  it('is one compact line with its text and time, no bubble or actions', async () => {
    const Message = (await import('../../src/renderer/src/components/Message.vue')).default
    const result = mount(Message, {
      message: { id: 'm1', role: 'update', text: 'Checked the logs; restarting next.',
        created_at: '2026-12-14T19:00:00Z', request_id: 'r1' },
      conversationId: 'c1', actions: true
    })
    mounted.push(result)
    await flush()
    const article = result.root.find('article')!
    expect(String(article.props.class)).toContain('msg-update')
    expect(article.find('time')).toBeDefined()
    expect(article.textContent()).not.toContain('Odin update')
    expect(article.props['aria-label']).toMatch(/update message at/)
    // The body is v-html (rendered markdown), so its text is the element's innerHTML here.
    const body = result.root.findAll((host) => String(host.props.class ?? '').includes('update-body'))
    expect(body).toHaveLength(1)
    expect(String(body[0]!.props.innerHTML)).toContain('Checked the logs; restarting next.')
    expect(result.root.findAll((host) => host.tag === 'button')).toEqual([])
    expect(result.root.findAll((host) => String(host.props.class ?? '').includes('avatar'))).toEqual([])
  })
})
