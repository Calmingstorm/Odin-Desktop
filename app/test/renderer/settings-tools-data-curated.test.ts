import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { ConfigField, ConfigMeta } from '../../src/shared/api'
import { flush, mount, type Host } from './component-host'

const ok = <T>(result: T) => ({ ok: true as const, result })
const ask = vi.fn(async (_request: unknown) => true)
vi.mock('../../src/renderer/src/dialog', () => ({ ask: (request: unknown) => ask(request) }))
let bridge: Record<string, ReturnType<typeof vi.fn>>
let fields: ConfigField[]
function field(path: string, type: ConfigField['type'] = 'boolean', desired: unknown = false, extra: Partial<ConfigField> = {}): ConfigField {
  return { path, section: path.split('.')[0]!, label: path, description: '', type, desired, effective: desired, default: desired, configured: true, sensitivity: 'public', apply_mode: 'hot', apply_handler: 'settings.set', apply_state: 'applied', constraints: {}, ...extra } as ConfigField
}
const meta = (): ConfigMeta => ({ revision: 'r1', fields }) as ConfigMeta
beforeEach(async () => {
  vi.resetModules()
  ask.mockReset().mockResolvedValue(true)
  fields = []
  bridge = {
    settingsSchema: vi.fn(async () => ok(meta())),
    settingsSet: vi.fn(async () => ok({ revision: 'r2', fields })),
    status: vi.fn(async () => ({ ok: false, error: { code: 'unavailable', message: 'offline' } })),
    secretsSet: vi.fn(async () => ok({ set: true })),
    secretsClear: vi.fn(async () => ok({ set: false })),
    emailLoginTest: vi.fn(async () => ok({ accepted: true })),
    toolsList: vi.fn(async () => ok({ tools: [{ name: 'read_file', description: 'Read a file.', enabled: true, state: 'available', input_schema: {} }], disabled_count: 0 })),
    toolsTimeoutsGet: vi.fn(async () => ok({ default_timeout: 30, overrides: { read_file: 10 } })),
    toolsTimeoutsSet: vi.fn(async () => ok({ default_timeout: 60, overrides: {} })),
    toolsSetEnabled: vi.fn(async () => ok({ tools: [], disabled_count: 1 })),
    computerStatus: vi.fn(async () => ok({ readiness: { management_available: true, foreground_available: false, native_qualified: false, input_supported: false, dispatch: 'none', reason: 'wayland_unavailable' }, session: null })),
    computerReconcile: vi.fn(async () => ok({ readiness: { management_available: true, foreground_available: false, dispatch: 'none', reason: 'quarantined' }, session: { session_id: 's1', generation: 3, state: 'quarantined', cleanup: { unknown_release: true }, recovery: { status: 'unknown', reason: 'owned_process_remaining', complete: false } } })),
    healthGet: vi.fn(async () => ok({ browser: { state: 'unconfigured', ready: false, reason: 'disabled' } })),
    memoryList: vi.fn(async () => ok({ global: { count: 0, keys: [] } })),
    memoryGet: vi.fn(async () => ok({ scope: 'global', entries: {} })),
    listsList: vi.fn(async () => ok({ items: [] })),
    knowledgeList: vi.fn(async () => ok([]))
  }
  ;(globalThis as unknown as { window: unknown }).window = { odin: bridge }
  ;(globalThis as unknown as { document: unknown }).document = { activeElement: null }
  const store = await import('../../src/renderer/src/stores/settings')
  store.settings.meta = meta()
})
async function view(name: string) {
  const v = mount((await import(`../../src/renderer/src/views/settings/${name}.vue`)).default)
  await flush()
  return v
}
function input(root: Host, id: string): Host { return root.findAll((n) => n.props.id === id)[0]! }
async function install(next: ConfigField[]): Promise<void> {
  fields = next
  ;(await import('../../src/renderer/src/stores/settings')).settings.meta = meta()
}

describe('curated Tools', () => {
  it('reveals collapsed setup from restart links without enabling or saving', async () => {
    await install([field('browser.enabled'), field('email.enabled'), field('browser.cdp_url', 'string', ''), field('email.smtp.host', 'string', '')])
    const Tools = (await import('../../src/renderer/src/views/settings/Tools.vue')).default
    for (const [path, label] of [['browser.cdp_url', 'Existing browser address'], ['email.smtp.host', 'Outgoing mail server']]) {
      const v = mount(Tools, { reveal: `${path}:1` })
      await flush()
      expect(v.root.textContent()).toContain(label)
      expect(bridge.settingsSet).not.toHaveBeenCalled()
      v.unmount()
    }
  })
  it('keeps Configure actionable while disabled, excludes tuning, and never enables on opening setup', async () => {
    await install([field('tools.enabled'), field('browser.enabled'), field('email.enabled'), field('browser.cdp_url', 'string', ''), field('email.smtp.host', 'string', ''), field('email.smtp.port', 'integer', 587), field('email.max_body_chars', 'integer', 1000), field('computer.platform', 'string', 'x11')])
    const v = await view('Tools')
    v.root.named('Configure browser').fire('click')
    v.root.named('Configure email').fire('click')
    await flush()
    expect(v.root.textContent()).toContain('Existing browser address')
    expect(v.root.textContent()).toContain('Outgoing mail server')
    expect(v.root.textContent()).not.toContain('Email body limit')
    expect(v.root.textContent()).not.toContain('computer.platform')
    const { settingsControlId } = await import('../../src/renderer/src/settings-accessibility')
    const address = input(v.root, settingsControlId('curated', 'email.smtp.host'))
    address.type('mail.example.org')
    address.fire('blur', { relatedTarget: null })
    address.fire('keydown', { key: 'Enter', preventDefault: () => undefined })
    await flush()
    expect(bridge.settingsSet).not.toHaveBeenCalled()
    v.root.named('Save Outgoing mail server').fire('click')
    await flush()
    expect(bridge.settingsSet).toHaveBeenCalledWith({ expected_revision: 'r1', changes: [{ path: 'email.smtp.host', value: 'mail.example.org' }] })
  })

  it('uses real availability switches and actionable filter no-results', async () => {
    const v = await view('Tools')
    const toggle = v.root.findAll((n) => n.props.role === 'switch')[0]!
    expect(toggle.props['aria-label']).toBe('read_file on or off')
    toggle.fire('change', { target: { checked: false } })
    await flush()
    expect(bridge.toolsSetEnabled).toHaveBeenCalledWith({ name: 'read_file', enabled: false })
    input(v.root, 'tool-filter').type('not-a-tool')
    await flush()
    expect(v.root.textContent()).toContain('No matching tools.')
    v.root.button('Clear filter').fire('click')
    await flush()
    expect(v.setup.filter).toBe('')
  })

  it('groups filtered switches as in Odin without dropping unmatched built-ins or changing the timeout list', async () => {
    const names = ['generate_audio', 'read_file', 'email_read', 'audio_library', 'http_probe', 'manage_list', 'computer_click', 'generate_image', 'get_tool_output', 'analyze_audio']
    const tools = names.map(name => ({ name, description: name === 'audio_library' ? 'Find saved voices.' : '', enabled: true, state: 'available', input_schema: {} }))
    bridge.toolsList!.mockResolvedValue(ok({ tools, disabled_count: 0 }))
    const v = await view('Tools')
    const groups = () => v.root.findAll(n => n.tag === 'ul' && n.props.class === 'manage-list').map(group => [
      group.props['aria-label'], group.findAll(n => n.props.role === 'switch').map(n => n.props['aria-label'])
    ])
    expect(groups()).toEqual([
      ['System & Commands', ['computer_click on or off', 'read_file on or off']],
      ['DevOps & Infrastructure', ['http_probe on or off']],
      ['Memory & State', ['manage_list on or off']],
      ['AI & Generation', ['analyze_audio on or off', 'audio_library on or off', 'generate_audio on or off', 'generate_image on or off']],
      ['Integrations', ['email_read on or off']],
      ['Other Tools', ['get_tool_output on or off']]
    ])
    input(v.root, 'tool-filter').type('  SAVED VOICES  ')
    await flush()
    expect(groups()).toEqual([['AI & Generation', ['audio_library on or off']]])
    expect(input(v.root, 'tool-names').options.map(option => option.value)).toEqual(names)
    expect(bridge.toolsSetEnabled).not.toHaveBeenCalled()
  })

  it.each(['generate_audio', 'audio_library'])('can switch %s off and back on independently even without a login', async (name) => {
    const other = name === 'generate_audio' ? 'audio_library' : 'generate_audio'
    const inventory = (enabled: boolean, reason: string) => ok({
      tools: [
        { name, description: 'Sound', enabled, state: enabled ? 'unavailable' : 'disabled', unavailable_reason: reason, input_schema: {} },
        { name: other, description: 'Sound', enabled: true, state: 'unavailable', unavailable_reason: 'No ChatGPT account is logged in.', input_schema: {} }
      ], disabled_count: enabled ? 0 : 1
    })
    bridge.toolsList!.mockResolvedValue(inventory(true, 'No ChatGPT account is logged in.'))
    bridge.toolsSetEnabled!.mockResolvedValueOnce(inventory(false, 'stale')).mockResolvedValueOnce(inventory(true, 'Codex is switched off.'))
    const v = await view('Tools')
    const toggle = () => input(v.root, `tool-enable-${name}`)
    const state = () => input(v.root, String(toggle().props['aria-describedby'])).textContent()
    expect(state()).toBe('Unavailable: No ChatGPT account is logged in.')
    for (const enabled of [false, true]) {
      expect(toggle().props.disabled).toBeFalsy()
      toggle().fire('change', { target: { checked: enabled } })
      await flush()
      expect(bridge.toolsSetEnabled).toHaveBeenLastCalledWith({ name, enabled })
      expect(toggle().checked).toBe(enabled)
      expect(input(v.root, `tool-enable-${other}`).checked).toBe(true)
      expect(state()).toBe(enabled ? 'Unavailable: Codex is switched off.' : 'Off')
    }
    expect(bridge.toolsSetEnabled).toHaveBeenCalledTimes(2)
  })

  it('explains unavailable media from the inventory only, preserving the fallback for older cores', async () => {
    const tools = [
      { name: 'generate_image', state: 'unavailable', unavailable_reason: ' Native image generation is switched off. ' },
      { name: 'analyze_audio', state: 'unavailable', unavailable_reason: 'The FFmpeg audio worker is unavailable.' },
      { name: 'audio_library', state: 'global_disabled', unavailable_reason: 'stale' },
      { name: 'generate_audio', state: 'available', unavailable_reason: 'stale' },
      { name: 'browser_click', state: 'unavailable' },
      { name: 'email_read', state: 'unavailable', unavailable_reason: '  ' }
    ].map(tool => ({ ...tool, description: '', enabled: true, input_schema: {} }))
    bridge.toolsList!.mockResolvedValue(ok({ tools, disabled_count: 0 }))
    const v = await view('Tools')
    expect(tools.map(tool => input(v.root, `tool-state-${tool.name}`).textContent())).toEqual([
      'Unavailable: Native image generation is switched off.', 'Unavailable: The FFmpeg audio worker is unavailable.',
      'Tools are off', 'Available', 'Not configured here', 'Not configured here'
    ])
  })

  it('retains consent, native unavailable guidance and unknown input-release quarantine', async () => {
    await install([field('computer.enabled')])
    bridge.computerStatus!.mockResolvedValue(ok({ readiness: { management_available: true, foreground_available: false, native_qualified: false, input_supported: false, dispatch: 'none', reason: 'wayland_unavailable' }, session: { session_id: 's1', generation: 3, state: 'quarantined', cleanup: { unknown_release: true }, recovery: { status: 'unknown', reason: 'controller_lost', complete: false } } }))
    const v = await view('Tools')
    expect(v.root.textContent()).toContain('not consent')
    expect(v.root.textContent()).toContain('Wayland input is not supported')
    expect(v.root.textContent()).toContain('Input release remains unverified.')
    expect(v.root.textContent()).toContain('Odin lost track of a computer-use session.')
    expect(v.root.findAll(n => n.props.class === 'settings-row-label').map(n => n.textContent())).not.toContain('s1')
    v.root.named('Check recovery for session s1').fire('click')
    await flush()
    expect(bridge.computerReconcile).toHaveBeenCalledWith({ session_id: 's1', generation: 3 })
    expect(v.root.textContent()).toContain('quarantined')
    expect(v.root.textContent()).toContain('Input release remains unverified.')
    expect(bridge.settingsSet).not.toHaveBeenCalled()
  })

  it('chooses which apps Odin may open beside the computer-use switch, through ordinary settings', async () => {
    await install([field('computer.enabled', 'boolean', true, { apply_handler: 'computer.activation.set' }), field('computer.open_app_allowlist', 'array', ['*'], { default: ['*'], apply_handler: null, constraints: { max_length: 64 } })])
    const v = await view('Tools')
    const section = v.root.findAll((n) => n.tag === 'section' && n.props['aria-label'] === 'Computer use')[0]!
    expect(section.textContent()).toContain('Apps Odin may open')
    const { settingsControlId } = await import('../../src/renderer/src/settings-accessibility')
    const list = input(section, settingsControlId('curated', 'computer.open_app_allowlist'))
    expect(list.value).toBe('*')
    list.type('')
    await flush()
    v.root.named('Save Apps Odin may open').fire('click')
    await flush()
    expect(bridge.settingsSet).toHaveBeenCalledWith({ expected_revision: 'r1', changes: [{ path: 'computer.open_app_allowlist', value: [] }] })
  })

  it('cancels timeout drafts without writing', async () => {
    const v = await view('Tools')
    v.setup.defaultTimeout = '200'
    v.root.named('Cancel timeout changes').fire('click')
    await flush()
    expect(v.setup.defaultTimeout).toBe('30')
    expect(bridge.toolsTimeoutsSet).not.toHaveBeenCalled()
  })
  it('hides empty Availability and missing cost/risk facts, but retains reported facts', async () => {
    bridge.toolsList!.mockResolvedValue(ok({ tools: [{ name: 'priced', description: 'Reported facts.', enabled: true, state: 'available', cost: 'low', input_schema: {} }], disabled_count: 0 }))
    const v = await view('Tools')
    expect(v.root.findAll(n => n.tag === 'h3').map(n => n.textContent())).not.toContain('Availability')
    expect(v.root.textContent()).toContain('Cost: low.')
    expect(v.root.textContent()).not.toContain('Risk:')
    expect(v.root.textContent()).not.toContain('not reported')
  })
})

describe('curated write-only email passwords', () => {
  it('blocks secret resubmission while a previous save outcome is unknown', async () => {
    const secret = field('email.smtp.password', 'string', null, { sensitivity: 'sensitive', secret_route: 'secrets.set', configured: true })
    await install([secret])
    ;(await import('../../src/renderer/src/stores/settings')).settings.unknownSave = true
    const v = mount((await import('../../src/renderer/src/components/settings/SecretControl.vue')).default, { field: secret, label: 'Outgoing mail password' })
    expect(v.root.find('input')!.props.disabled).toBe(true)
    v.root.find('input')!.type('must-not-submit')
    v.root.named('Replace outgoing mail password').fire('click')
    await flush()
    expect(bridge.secretsSet).not.toHaveBeenCalled()
  })

  it('stores only explicit intent, never reads back, preserves new typing and confirms removal', async () => {
    const secret = field('email.smtp.password', 'string', null, { sensitivity: 'sensitive', secret_route: 'secrets.set', configured: true })
    await install([secret])
    let settle!: (answer: unknown) => void
    bridge.secretsSet!.mockImplementationOnce(() => new Promise((resolve) => { settle = resolve }))
    const v = mount((await import('../../src/renderer/src/components/settings/SecretControl.vue')).default, { field: secret, label: 'Outgoing mail password', help: 'Store a new password.' })
    const password = v.root.find('input')!
    expect(password.value).toBe('')
    password.type('first-password')
    await flush()
    expect(bridge.secretsSet).not.toHaveBeenCalled()
    v.root.named('Replace outgoing mail password').fire('click')
    await flush()
    expect(password.value).toBe('')
    expect(password.props.disabled).toBe(false)
    password.type('new-unsaved-password')
    settle(ok({ set: true }))
    await flush()
    expect(bridge.secretsSet).toHaveBeenCalledExactlyOnceWith({ path: 'email.smtp.password', value: 'first-password' })
    expect(password.value).toBe('new-unsaved-password')
    expect(v.root.textContent()).not.toContain('first-password')
    ask.mockResolvedValueOnce(false)
    v.root.named('Remove outgoing mail password…').fire('click')
    await flush()
    expect(bridge.secretsClear).not.toHaveBeenCalled()
    v.root.named('Remove outgoing mail password…').fire('click')
    await flush()
    expect(bridge.secretsClear).toHaveBeenCalledExactlyOnceWith({ path: 'email.smtp.password' })
  })
})

describe('mail login test', () => {
  async function open(protocol: 'smtp' | 'imap', configured: boolean | null = true) {
    const { state } = await import('../../src/renderer/src/store')
    const { settings, loadSettings } = await import('../../src/renderer/src/stores/settings')
    state.app.link = 'ready'
    state.app.coreInstanceId = 'local-test'
    const secret = field(`email.${protocol}.password`, 'string', null, { sensitivity: 'sensitive', secret_route: 'secrets.set', configured })
    fields = [field(`email.${protocol}.host`, 'string', 'mail.invalid'), field(`email.${protocol}.port`, 'integer', protocol === 'smtp' ? 465 : 993),
      field(`email.${protocol}.username`, 'string', '<user>'), secret]
    await loadSettings()
    const v = mount((await import('../../src/renderer/src/components/settings/SecretControl.vue')).default, { field: secret, label: 'Mail password' })
    return { ...v, password: v.root.find('input')!, test: v.root.named(`Test ${protocol.toUpperCase()} login`), settings, state }
  }

  it('uses the saved IMAP account with a blank input and never reads back or saves a password', async () => {
    const { root, password, test, settings } = await open('imap')
    expect(root.textContent()).toContain('saved server and username')
    expect(root.textContent()).toContain('<user> at mail.invalid:993')
    expect(root.find('user')).toBeUndefined()
    expect(root.textContent()).toContain('stored one if blank')
    expect(test.props.disabled).toBe(false)
    test.fire('click')
    await flush()
    expect(bridge.emailLoginTest).toHaveBeenCalledExactlyOnceWith({ protocol: 'imap', expected_revision: 'r1' })
    expect(root.textContent()).toContain('Login accepted.')
    expect(password.value).toBe('')
    expect(settings.fields).toEqual({})
    expect(bridge.secretsSet).not.toHaveBeenCalled()
    expect(bridge.settingsSet).not.toHaveBeenCalled()
    expect(bridge.settingsSchema).toHaveBeenCalledTimes(1)
    password.type('new draft')
    await flush()
    expect(root.textContent()).not.toContain('Login accepted.')
  })

  it('tests a literal SMTP draft without saving it or submitting unsaved server edits', async () => {
    const { settings, unmount } = await open('smtp', false)
    unmount()
    const { root } = await view('Tools')
    root.named('Configure email').fire('click')
    await flush()
    const test = root.named('Test SMTP login')
    expect(test.props.disabled).toBe(true)
    test.fire('click')
    expect(bridge.emailLoginTest).not.toHaveBeenCalled()
    const { settingsControlId } = await import('../../src/renderer/src/settings-accessibility')
    input(root, settingsControlId('curated', 'email.smtp.host')).type('draft.invalid')
    const password = input(root, settingsControlId('curated', 'email.smtp.password'))
    const draft = '  unsaved fixture  '
    password.type(draft)
    await flush()
    expect(test.props.disabled).toBe(false)
    bridge.emailLoginTest!.mockResolvedValueOnce(ok({ accepted: false }))
    test.fire('click')
    await flush()
    expect(bridge.emailLoginTest).toHaveBeenCalledExactlyOnceWith({ protocol: 'smtp', expected_revision: 'r1', password: draft })
    expect(password.value).toBe(draft)
    expect(root.textContent()).toContain('<user> at mail.invalid:465')
    expect(root.textContent()).not.toContain('draft.invalid')
    expect(root.textContent()).toContain('Login failed.')
    expect(root.textContent()).not.toContain(draft.trim())
    expect(JSON.stringify(settings)).not.toContain(draft.trim())
    expect(bridge.settingsSet).not.toHaveBeenCalled()
    expect(bridge.secretsSet).not.toHaveBeenCalled()
    root.named('Store outgoing mail password').fire('click')
    await flush()
    expect(bridge.secretsSet).toHaveBeenCalledExactlyOnceWith({ path: 'email.smtp.password', value: draft })
  })

  it('ignores duplicate clicks and a late result after changing and reverting a draft', async () => {
    const { root, password, test } = await open('imap', null)
    expect(test.props.disabled).toBe(true)
    password.type('one')
    let finish!: (value: unknown) => void
    bridge.emailLoginTest!.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    test.fire('click')
    test.fire('click')
    await flush()
    expect(test.props.disabled).toBe(true)
    expect(root.textContent()).toContain('Testing login')
    password.type('two')
    password.type('one')
    finish(ok({ accepted: true }))
    await flush()
    expect(root.textContent()).not.toContain('Login accepted')
    expect(bridge.emailLoginTest).toHaveBeenCalledTimes(1)
    expect(test.props.disabled).toBe(false)
  })

  it('does not rebind a draft to a changed saved host, and discards the earlier result', async () => {
    const { settings, root, test, password } = await open('smtp')
    password.type('old draft')
    let finish!: (value: unknown) => void
    bridge.emailLoginTest!.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    test.fire('click')
    settings.meta!.revision = 'r2'
    settings.meta!.fields[0]!.desired = 'changed.invalid'
    finish(ok({ accepted: true }))
    await flush()
    expect(root.textContent()).not.toContain('Login accepted')
    expect(root.textContent()).toContain('saved mail account changed')
    expect(root.textContent()).toContain('<user> at changed.invalid:465')
    expect(test.props.disabled).toBe(true)
    test.fire('click')
    expect(bridge.emailLoginTest).toHaveBeenCalledTimes(1)
    root.named('Cancel mail password draft').fire('click')
    await flush()
    test.fire('click')
    expect(bridge.emailLoginTest).toHaveBeenLastCalledWith({ protocol: 'smtp', expected_revision: 'r2' })
  })

  it('refuses a stale schema, mail saves, unknown outcomes, lost authority and recovery', async () => {
    const { settings, state, test } = await open('smtp')
    settings.fields['email.smtp.port'] = { status: 'saving' }
    test.fire('click')
    delete settings.fields['email.smtp.port']
    settings.unknownSave = true
    test.fire('click')
    settings.unknownSave = false
    state.settingsRevision = 'r2'
    test.fire('click')
    state.settingsRevision = null
    const secret = settings.meta!.fields.pop()!
    test.fire('click')
    settings.meta!.fields.push(secret)
    state.recoveryEpoch++
    test.fire('click')
    await flush()
    expect(test.props.disabled).toBe(true)
    expect(bridge.emailLoginTest).not.toHaveBeenCalled()
  })

  it('never renders failure details, retries a request or marks a save unknown', async () => {
    const { settings, root, test, password } = await open('imap')
    const draft = 'private fixture'
    password.type(draft)
    bridge.emailLoginTest!.mockRejectedValueOnce(new Error(draft))
      .mockResolvedValueOnce({ ok: false, error: { code: 'no_receipt', message: draft } })
      .mockResolvedValueOnce({ ok: false, error: { code: 'stale_binding', message: draft } })
    for (const [index, expected] of ['Could not confirm login', 'Could not confirm login', 'Settings changed'].entries()) {
      test.fire('click')
      await flush()
      expect(root.textContent()).toContain(expected)
      expect(root.textContent()).not.toContain(draft)
      expect(bridge.emailLoginTest).toHaveBeenCalledTimes(index + 1)
    }
    expect(settings.unknownSave).toBe(false)
    expect(test.props.disabled).toBe(true)
    test.fire('click')
    expect(bridge.emailLoginTest).toHaveBeenCalledTimes(3)
    expect(settings.notice).toBe('')
    expect(bridge.secretsSet).not.toHaveBeenCalled()
  })
})

describe('explicit browser access expansion', () => {
  it('confirms expansion, respects cancellation, and does not prompt on narrowing', async () => {
    await install([field('browser.allow_private_targets', 'array', ['127.0.0.1'])])
    const v = await view('Tools')
    v.root.named('Configure browser').fire('click')
    await flush()
    const textarea = v.root.find('textarea')!
    textarea.type('127.0.0.1\n192.168.1.13')
    await flush()
    ask.mockResolvedValueOnce(false)
    v.root.named('Save Private browser destinations').fire('click')
    await flush()
    expect(ask).toHaveBeenCalledWith(expect.objectContaining({ title: 'Change access policy?', confirmLabel: 'Save access changes', danger: true }))
    expect(bridge.settingsSet).not.toHaveBeenCalled()
    v.root.named('Save Private browser destinations').fire('click')
    await flush()
    expect(bridge.settingsSet).toHaveBeenCalledWith({ expected_revision: 'r1', changes: [{ path: 'browser.allow_private_targets', value: ['127.0.0.1', '192.168.1.13'] }] })
    ask.mockClear()
    textarea.type('')
    await flush()
    v.root.named('Save Private browser destinations').fire('click')
    await flush()
    expect(ask).not.toHaveBeenCalled()
    expect(bridge.settingsSet).toHaveBeenCalledTimes(2)
  })
})

describe('Advanced allowlist', () => {
  it('reaches every allowlisted tuning field and structured container, never leftovers, and clears no-results', async () => {
    const { ADVANCED_FIELDS, ADVANCED_CATEGORIES } = await import('../../src/renderer/src/settings-presentation')
    await install([...ADVANCED_FIELDS.map((entry) => field(entry.path, 'integer', 30)), field('browser.default_timeout_ms', 'integer', 30)])
    const v = await view('Advanced')
    for (const entry of ADVANCED_FIELDS) expect(v.root.textContent()).toContain(entry.label)
    for (const category of ADVANCED_CATEGORIES) expect(v.root.textContent()).toContain(category)
    expect(v.root.textContent()).not.toContain('browser.default_timeout_ms')
    const search = v.root.findAll((n) => n.props.type === 'search')[0]!
    search.type('nothing-matches-this')
    await flush()
    expect(v.root.textContent()).toContain('No matching Advanced settings.')
    v.root.button('Clear search').fire('click')
    await flush()
    expect(v.root.textContent()).toContain('Concurrent SSH commands')
  })
})

describe('Data and privacy nested state', () => {
  it('confirms one conversation deletion and respects Cancel without dispatch', async () => {
    const v = await view('DataPrivacy')
    ask.mockResolvedValueOnce(false)
    await (v.setup.removeConversation as (id: string, title: string) => Promise<void>)('private-id', 'My notes')
    expect(ask).toHaveBeenCalledWith(expect.objectContaining({ title: 'Delete this conversation?', message: '“My notes” and its messages are permanently deleted. Other conversations are not changed.', danger: true }))
  })

  it('retains scope management, conversations and policy without duplicate tuning', async () => {
    await install([field('learning.enabled'), field('sessions.archive_max_files', 'integer', 20), field('attachments.retention_hours', 'integer', 24)])
    const v = await view('DataPrivacy')
    expect(v.root.textContent()).toContain('Learning and search')
    expect(v.root.textContent()).toContain('Everywhere')
    v.root.named('Open Everywhere memory').fire('click')
    await flush()
    expect(bridge.memoryGet).toHaveBeenCalledWith({ scope: 'global' })
    v.root.button('Conversations').fire('click')
    await flush()
    expect(v.root.textContent()).toContain('No conversations to show. Start a conversation in chat.')
    expect(v.root.textContent()).toContain('Archived conversation count')
    expect(v.root.textContent()).not.toContain('Attachment retention')
    expect(v.root.findAll((n) => n.tag === 'button' && n.textContent().includes('Export'))).toHaveLength(0)
  })

  it('lays memory out in fixed columns where only the key and value wrap (1.0.5)', async () => {
    // Settings cards break words anywhere, which squeezed Pick and Edit to a letter per line.
    bridge.memoryList!.mockResolvedValue(ok({ global: { count: 1, keys: ['sudo_on_permission_block'] } }))
    bridge.memoryGet!.mockResolvedValue(ok({ scope: 'global', entries: { sudo_on_permission_block: 'Try sudo -n before reporting a permission failure.' } }))
    await install([field('learning.enabled')])
    const v = await view('DataPrivacy')
    v.root.named('Open Everywhere memory').fire('click')
    await flush()
    const table = v.root.findAll((n) => n.tag === 'table' && String(n.props.class).includes('memory'))[0]!
    expect(table.findAll((n) => n.tag === 'col').map((n) => n.props.class ?? '')).toEqual(['memory-pick', 'memory-key', '', 'memory-edit'])
    const cells = table.findAll((n) => n.tag === 'td')
    expect(cells.map((n) => String(n.props.class ?? '').split(' ').includes('wrap'))).toEqual([false, true, true, false])
    expect(cells[0]!.textContent()).toContain('Pick')
    expect(cells[3]!.textContent()).toContain('Edit')
  })
})
