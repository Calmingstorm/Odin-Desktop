import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flush, mount, Host, type Mounted } from './component-host'
import type { ConfigField } from '../../src/shared/api'

const ok = (result: unknown) => ({ ok: true, result })
const field = (path: string, desired: unknown): ConfigField => ({ path, desired, effective: desired, type: typeof desired, enum: null, constraints: {}, sensitivity: 'public', apply_handler: path === 'llm_provider.model' ? 'models.main.set' : 'providers.codex.set', apply_state: 'applied', nullable: false, configured: null } as ConfigField)
const row = (ref: string, values: string[] | null) => ({ ref, name: ref, effort_capabilities: { values, restrictions_known: values !== null, source: 'core_validation' } })
let mounted: Mounted | undefined, bridge: Record<string, any>, listeners: Record<string, any>, settings: any, state: any
const control = (id: string): Host => mounted!.root.findAll((node) => node.props.id === id)[0]!
const choices = (id: string) => control(id).findAll(node => node.tag === 'button')
const choice = (id: string, value: string) => choices(id).find(node => node.props.value === value)!
beforeEach(async () => {
  vi.resetModules()
  listeners = {}
  vi.stubGlobal('document', { activeElement: null, addEventListener: vi.fn((name, fn) => { listeners[name] = fn }), removeEventListener: vi.fn((name) => { delete listeners[name] }) })
  bridge = {
    settingsSchema: vi.fn(async () => ok(settings.meta)),
    modelsStatus: vi.fn(async () => ok({ model_catalogue: { codex: [row('gpt-6.1-sol', ['low', 'high']), row('gpt-6-luna', ['high', 'xhigh'])], compat: [row('compat:no-effort', []), row('compat:unknown', null)], ollama: [row('ollama:local', [])] } })),
    editLeaf: vi.fn(async ({ params }: any) => { settings.meta.fields.find((item: ConfigField) => item.path === 'llm_provider.model').desired = params.model; return ok({ status: 'updated' }) }),
    status: vi.fn(async () => ({ ok: false, error: { code: 'unavailable', message: 'Unavailable' } })),
    usage: vi.fn(async () => ({ ok: false, error: { code: 'unavailable', message: 'Unavailable' } }))
  }
  vi.stubGlobal('window', { odin: bridge })
  ;({ settings } = await import('../../src/renderer/src/stores/settings'))
  ;({ state } = await import('../../src/renderer/src/store'))
  settings.meta = { revision: 'r1', schema_version: 1, status: { counts: {} }, fields: [field('llm_provider.model', 'gpt-6.1-sol'), field('openai_codex.enabled', true), field('openai_compatible.enabled', false), field('ollama.enabled', false), field('openai_codex.reasoning_effort', 'high'), field('openai_compatible.reasoning_effort', 'low')] }
  mounted = mount((await import('../../src/renderer/src/components/HeaderModelSwitcher.vue')).default, { model: { main: 'gpt-6.1-sol', effort: 'high', provider: 'codex' } })
  await flush()
})
afterEach(() => { mounted?.unmount(); mounted = undefined; vi.unstubAllGlobals() })
async function open(): Promise<void> { mounted!.root.named('gpt-6.1-sol · High · Change main model and reasoning effort').fire('click'); await flush() }
async function browse(): Promise<void> { mounted!.root.findAll(n => n.props.class === 'model-heading')[0]!.fire('click'); await flush() }
async function changeEffort(): Promise<void> { await open(); control('header-effort').type('0'); await flush() }
describe('header main model atomic switcher', () => {
  it('names the model buttons by the visible name and effort, even after the catalogue loads', async () => {
    mounted!.unmount()
    settings.meta.fields[0].desired = 'compat:sample'
    settings.meta.fields.find((item: ConfigField) => item.path === 'openai_compatible.enabled').desired = true
    bridge.modelsStatus.mockResolvedValueOnce(ok({ model_catalogue: { compat: [
      { ...row('compat:sample', ['low', 'xhigh']), name: 'Sample Model' }, row('compat:no-effort', [])
    ] } }))
    mounted = mount((await import('../../src/renderer/src/components/HeaderModelSwitcher.vue')).default,
      { model: { main: 'compat:sample', effort: 'xhigh', provider: 'compat' } })
    const trigger = mounted.root.named('sample · Extra high · Change main model and reasoning effort')
    expect(trigger.textContent()).toBe('sample · Extra high')
    await trigger.fire('click'); await flush()
    expect(mounted.root.named('Sample Model · Extra high · Change main model and reasoning effort').textContent()).toBe('Sample Model · Extra high')
    mounted.root.named('Sample Model · Low · Choose model').fire('click'); await flush()
    expect(choice('header-model', 'compat:sample').props['aria-label']).toBe('Sample Model · compat:sample · Compatible')
    mounted.root.named('no-effort · Compatible').fire('click'); await flush()
    expect(mounted.root.named('no-effort · Choose model').textContent()).toBe('no-effort')
  })

  it('orders recognized levels by strength without inserting missing stops', async () => {
    bridge.modelsStatus.mockResolvedValueOnce(ok({ model_catalogue: { codex: [row('gpt-6.1-sol', ['high', 'low', 'xhigh'])] } }))
    await open()
    expect(control('header-effort').value).toBe(1)
    expect(control('header-effort').props.max).toBe(2)
    const fill = () => mounted!.root.findAll(node => node.props.class === 'effort-fill')[0]!.props.style
    expect(fill()).toMatchObject({ width: '50%' })
    control('header-effort').type('0'); await flush()
    expect(control('header-effort').props['aria-valuetext']).toBe('Low')
    expect(fill()).toMatchObject({ width: '0%' })
    control('header-effort').type('2'); await flush()
    expect(fill()).toMatchObject({ width: '100%' })
    expect(bridge.editLeaf).not.toHaveBeenCalled()
  })
  it('starts on effort, with a second layer for models and a non-committing Escape', async () => {
    await open()
    expect(control('header-model')).toBeUndefined()
    expect(control('header-effort').props).toMatchObject({ type: 'range', 'aria-valuetext': 'High', max: 1 })
    await browse()
    expect(control('header-effort')).toBeUndefined()
    listeners.keydown({ key: 'Escape', preventDefault: vi.fn(), stopPropagation: vi.fn() }); await flush()
    expect(control('header-model')).toBeUndefined()
    expect(control('header-effort').props['aria-valuetext']).toBe('High')
    expect(bridge.editLeaf).not.toHaveBeenCalled()
  })
  it('preserves an off saved selection but offers only enabled alternatives, cancel does not write', async () => {
    settings.meta.fields[0].desired = 'compat:no-effort'
    await open(); await browse()
    expect(choice('header-model', 'compat:no-effort').props['aria-pressed']).toBe(true)
    expect(choices('header-model').map((node) => [node.props.value, node.props.disabled])).toEqual([['compat:no-effort', true], ['gpt-6.1-sol', false], ['gpt-6-luna', false]])
    expect(mounted!.root.textContent()).toContain('OpenAI-compatible is off. This saved selection is kept.')
    await browse()
    expect(mounted!.root.button('Save').props.disabled).toBe(true)
    mounted!.root.button('Cancel').fire('click'); await flush()
    expect(bridge.editLeaf).not.toHaveBeenCalled()
  })
  it('moves focus to the slider when a supported effort replaces the choice buttons', async () => {
    settings.meta.fields.find((item: ConfigField) => item.path === 'openai_codex.reasoning_effort').desired = 'low'
    await open(); await browse()
    choice('header-model', 'gpt-6-luna').fire('click'); await flush()
    let focused: Host | undefined
    Object.assign(Host.prototype, { __v_skip: true, focus(this: Host) { focused = this } })
    try {
      mounted!.root.button('High').fire('click'); await flush()
      expect(focused?.props.id).toBe('header-effort')
      expect(bridge.editLeaf).not.toHaveBeenCalled()
    } finally {
      Reflect.deleteProperty(Host.prototype, 'focus'); Reflect.deleteProperty(Host.prototype, '__v_skip')
    }
  })
  it('never picks an invalid effort automatically and disables unknown effort saves', async () => {
    settings.meta.fields.find((item: ConfigField) => item.path === 'openai_codex.reasoning_effort').desired = 'low'
    await open(); await browse()
    choice('header-model', 'gpt-6-luna').fire('click'); await flush()
    expect(control('header-effort')).toBeUndefined()
    expect(mounted!.root.textContent()).toContain('Low is unavailable')
    expect(mounted!.root.button('Save').props.disabled).toBe(true)
    settings.meta.fields.find((item: ConfigField) => item.path === 'openai_compatible.enabled').desired = true
    await flush()
    await browse(); choice('header-model', 'compat:unknown').fire('click'); await flush()
    expect(control('header-effort')).toBeUndefined()
    expect(mounted!.root.textContent()).toContain('Supported effort choices are not known')
    expect(mounted!.root.button('Save').props.disabled).toBe(true)
  })
  it('saves a model without effort capabilities with no invented effort argument', async () => {
    settings.meta.fields.find((item: ConfigField) => item.path === 'openai_compatible.enabled').desired = true
    await open(); await browse(); choice('header-model', 'compat:no-effort').fire('click'); await flush()
    expect(mounted!.root.findAll((node) => node.props.id === 'header-effort')).toHaveLength(0)
    mounted!.root.button('Save').fire('click'); await flush()
    expect(bridge.editLeaf).toHaveBeenCalledWith({ method: 'models.main.set', params: { model: 'compat:no-effort', expected_revision: 'r1' } })
  })
  it('closes on Escape, outside click and core changes, unregistering listeners', async () => {
    await open()
    const preventDefault = vi.fn(), stopPropagation = vi.fn()
    listeners.keydown({ key: 'Escape', preventDefault, stopPropagation }); await flush()
    expect(preventDefault).toHaveBeenCalledOnce(); expect(stopPropagation).toHaveBeenCalledOnce()
    expect(mounted!.root.findAll((node) => node.props.role === 'dialog')).toHaveLength(0)
    await open(); listeners.pointerdown({ target: new Host('outside') }); await flush()
    expect(mounted!.root.findAll((node) => node.props.role === 'dialog')).toHaveLength(0)
    await open(); state.recoveryEpoch++; await flush()
    expect(mounted!.root.findAll((node) => node.props.role === 'dialog')).toHaveLength(0)
    mounted!.unmount(); mounted = undefined
    expect(listeners).toEqual({})
    expect(bridge.editLeaf).not.toHaveBeenCalled()
  })
  it('shows errors inline and keeps the draft for deliberate retry', async () => {
    bridge.editLeaf.mockResolvedValue({ ok: false, error: { code: 'validation', message: 'Rejected pair' } })
    await changeEffort(); mounted!.root.button('Save').fire('click'); await flush()
    expect(mounted!.root.findAll((node) => node.props.role === 'alert')[0]!.textContent()).toBe('Rejected pair')
    expect(control('header-effort').props['aria-valuetext']).toBe('Low')
    await browse()
    expect(choice('header-model', 'gpt-6.1-sol').props['aria-pressed']).toBe(true)
    expect(bridge.editLeaf).toHaveBeenCalledOnce()
  })
  it('reports an unknown save outcome rather than a stale field error and never retries it', async () => {
    bridge.editLeaf.mockResolvedValue({ ok: false, error: { code: 'outcome_unknown', disposition: 'outcome_unknown', message: 'Old field message' } })
    await changeEffort(); mounted!.root.button('Save').fire('click'); await flush()
    expect(mounted!.root.findAll((node) => node.props.role === 'alert')[0]!.textContent()).toContain('The save outcome could not be confirmed')
    expect(bridge.editLeaf).toHaveBeenCalledOnce()
  })
  it('does not reopen a cancelled popup when its in-flight save settles', async () => {
    let resolve!: (value: unknown) => void
    bridge.editLeaf.mockImplementation(() => new Promise((done) => { resolve = done }))
    await changeEffort(); mounted!.root.button('Save').fire('click'); await flush()
    expect(mounted!.root.button('Saving…').props.disabled).toBe(true)
    mounted!.root.button('Cancel').fire('click'); await flush()
    resolve(ok({ status: 'updated' })); await flush()
    expect(mounted!.root.findAll((node) => node.props.role === 'dialog')).toHaveLength(0)
    expect(bridge.editLeaf).toHaveBeenCalledOnce()
  })
  it.each(['read-error', 'read-throw', 'no-method', 'settings-error', 'empty'])('reports %s without allowing a write', async (failure) => {
    if (failure === 'read-error') bridge.modelsStatus.mockResolvedValue({ ok: false, error: { message: 'Read failed' } })
    if (failure === 'read-throw') bridge.modelsStatus.mockRejectedValue(new Error('offline'))
    if (failure === 'no-method') delete bridge.modelsStatus
    if (failure === 'settings-error') bridge.settingsSchema.mockResolvedValue({ ok: false, error: { code: 'offline', message: 'Settings failed' } })
    if (failure === 'empty') bridge.modelsStatus.mockResolvedValue(ok({}))
    await open()
    expect(mounted!.root.button('Save').props.disabled).toBe(true)
    expect(mounted!.root.textContent()).toMatch(/unavailable|could not be read|failed/)
    expect(bridge.editLeaf).not.toHaveBeenCalled()
  })
  it('discards a read after the popup closes and toggles the chip without writing', async () => {
    let resolve!: (value: unknown) => void
    bridge.modelsStatus.mockImplementation(() => new Promise((done) => { resolve = done }))
    await open()
    expect(mounted!.root.textContent()).toContain('Loading')
    await open()
    resolve(ok({ model_catalogue: { codex: [row('gpt-6.1-sol', ['high'])] } })); await flush()
    expect(mounted!.root.findAll((node) => node.props.role === 'dialog')).toHaveLength(0)
  })
  it('filters by provider and name without committing or changing the draft', async () => {
    await open(); await browse()
    const search = mounted!.root.find('input')!
    search.type('Codex luna'); await flush()
    expect(choices('header-model').map(node => node.props.value)).toEqual(['gpt-6-luna'])
    search.type(''); await flush()
    expect(choice('header-model', 'gpt-6.1-sol').props['aria-pressed']).toBe(true)
    expect(bridge.editLeaf).not.toHaveBeenCalled()
  })
  it('picks by keyboard: arrows walk the enabled models, Enter takes the first match, and neither sends the message', async () => {
    let active: Host | null = null
    const methods = { focus(this: Host) { active = this }, querySelectorAll(this: Host) { return this.findAll(node => node.tag === 'button' && !node.props.disabled) } }
    Object.assign(Host.prototype, { __v_skip: true, ...methods })
    try {
      settings.meta.fields[0].desired = 'compat:no-effort'
      await open(); await browse()
      const search = mounted!.root.find('input')!
      const press = async (target: Host, key: string, extra = {}) => { const preventDefault = vi.fn(); (target === search ? search : control('header-model')).fire('keydown', { key, target, preventDefault, ...extra }); await flush(); return preventDefault }
      const enabled = ['gpt-6.1-sol', 'gpt-6-luna']
      expect(await press(search, 'ArrowDown')).toHaveBeenCalledOnce()
      expect(active!.props.value).toBe(enabled[0]) // the switched-off model is passed over
      await press(active!, 'ArrowDown'); expect(active!.props.value).toBe(enabled[1])
      await press(active!, 'ArrowDown'); expect(active).toBe(search)
      await press(search, 'ArrowUp'); expect(active!.props.value).toBe(enabled[1])
      await press(active!, 'ArrowUp'); await press(active!, 'ArrowUp'); expect(active).toBe(search)
      expect(await press(search, 'a')).not.toHaveBeenCalled()
      search.type('luna'); await flush()
      expect(await press(search, 'Enter', { isComposing: true })).toHaveBeenCalledOnce()
      expect(control('header-model')).toBeDefined()
      search.type('nothing like it'); await flush()
      await press(search, 'Enter'); expect(control('header-model')).toBeDefined()
      search.type('luna'); await flush()
      expect(await press(search, 'Enter')).toHaveBeenCalledOnce()
      expect(control('header-model')).toBeUndefined()
      expect(mounted!.root.textContent()).toContain('gpt-6-luna')
      expect(bridge.editLeaf).not.toHaveBeenCalled()
    } finally { for (const name of ['__v_skip', ...Object.keys(methods)]) Reflect.deleteProperty(Host.prototype, name) }
  })
  it('opens where there is more room, inside the window, and closes when focus leaves it', async () => {
    const trigger = mounted!.root.named('gpt-6.1-sol · High · Change main model and reasoning effort')
    let rect = { top: 640, bottom: 670, right: 700 }
    Object.assign(trigger, { getBoundingClientRect: () => rect })
    Object.assign(mounted!.root.find('div')!, { contains: (node: Host) => node === trigger })
    Object.assign(window, { innerWidth: 1000, innerHeight: 720 })
    const dialog = () => mounted!.root.findAll(node => node.props.role === 'dialog')[0]
    await open()
    expect(dialog()!.props.style).toEqual({ right: '300px', bottom: '86px', maxHeight: '622px' })
    await open()
    rect = { top: 20, bottom: 50, right: 990 }
    Object.assign(window, { innerWidth: 320 })
    await open()
    expect(dialog()!.props.style).toEqual({ right: '12px', top: '56px', maxHeight: '652px' })
    const wrapper = mounted!.root.find('div')!
    wrapper.fire('focusout', { relatedTarget: null }); wrapper.fire('focusout', { relatedTarget: trigger }); await flush()
    expect(dialog()).toBeDefined()
    wrapper.fire('focusout', { relatedTarget: new Host('textarea') }); await flush()
    expect(dialog()).toBeUndefined()
  })
  it('takes the provider mark from the model when the core names a provider it does not know', async () => {
    mounted!.unmount()
    mounted = mount((await import('../../src/renderer/src/components/HeaderModelSwitcher.vue')).default, { model: { main: 'ollama:qwen3', effort: '', provider: 'new-provider' } })
    expect(mounted.setup.serving).toBe('ollama')
    expect(mounted.root.find('button')!.textContent()).toBe('qwen3')
  })
  it('uses filtered single-name options, model-valid efforts and the existing atomic owner', async () => {
    expect(mounted!.root.named('gpt-6.1-sol · High · Change main model and reasoning effort').textContent()).toBe('gpt-6.1-sol · High')
    await open(); await browse()
    expect(choices('header-model').map((node) => node.props['aria-label'])).toEqual(['gpt-6.1-sol · Codex', 'gpt-6-luna · Codex'])
    choice('header-model', 'gpt-6-luna').fire('click'); await flush()
    expect(control('header-effort').props['aria-valuetext']).toBe('High')
    control('header-effort').type('1'); await flush()
    expect(control('header-effort').props['aria-valuetext']).toBe('Extra high')
    expect(bridge.editLeaf).not.toHaveBeenCalled()
    mounted!.root.button('Save').fire('click'); await flush()
    expect(bridge.editLeaf).toHaveBeenCalledExactlyOnceWith({ method: 'models.main.set', params: { model: 'gpt-6-luna', reasoning_effort: 'xhigh', expected_revision: 'r1' } })
    expect(mounted!.root.findAll((node) => node.props.role === 'dialog')).toHaveLength(0)
  })
})
