import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { McpSave, McpServer, McpStatus } from '../../src/shared/api'
import { flush, mount, type Host, type Mounted } from './component-host'

const row = (name: string, enabled: boolean, available: boolean): McpServer => ({
  name, state: enabled && available ? 'connected' : 'disabled', enabled, transport: 'stdio', header_keys: [], env_keys: [], url_display: null,
  discovered_count: 0, published_count: 0, excluded_count: 0, published_tools: [], last_error: '', blocked_reason: '',
  last_refresh_age_seconds: null, stderr_tail: ''
})

function gate() {
  let release!: () => void
  const wait = new Promise<void>((resolve) => { release = resolve })
  return { wait, release }
}

const limits = { max_published_tools_per_server: 17, max_published_tools_global: 65 }
const drafts = {
  limits,
  Add: { name: 'search', transport: 'stdio', command: 'uvx' },
  Edit: { name: 'files', transport: 'stdio', command: 'uvx' },
  Remove: { name: 'files' }
}
type Draft = keyof typeof drafts
const forms = ['Add', 'Edit', 'Remove'] as const

function core() {
  let revision = 1
  let enabled = true
  let perServer = 10
  let global = 50
  const servers = new Map([['docs', true], ['files', true]])
  const switchReply = gate()
  const saved: unknown[] = []
  const status = (): McpStatus => {
    const rows = Array.from(servers, ([name, on]) => row(name, on, enabled))
    const active = rows.filter((server) => server.enabled).length
    return {
      revision: `r${revision}`, enabled, servers: rows, server_count: rows.length, enabled_server_count: active,
      connected_count: enabled ? active : 0, published_tool_count: 0,
      max_published_tools_per_server: perServer, max_published_tools_global: global
    }
  }

  // Commit before holding the switch reply. An early second request really is stale,
  // and a later status read must not change the revision in the held receipt.
  function save<T>(change: (params: T) => void, isSwitch = false) {
    return vi.fn(async (params: T & { expected_revision?: string }) => {
      const previous_rev = `r${revision}`
      if (params.expected_revision !== previous_rev) {
        return { ok: false as const, error: { code: 'stale_binding', message: 'Settings changed elsewhere', disposition: 'rejected' } }
      }
      change(params)
      revision++
      const reply = { ok: true as const, result: status(), settings_change: { previous_rev, rev: `r${revision}` } }
      if (isSwitch) await switchReply.wait
      else saved.push(params)
      return reply
    })
  }
  const api = {
    mcpStatus: vi.fn(async () => ({ ok: true, result: status() })),
    mcpSetEnabled: save((p: { name: string; enabled: boolean }) => servers.set(p.name, p.enabled), true),
    mcpSetGlobalEnabled: save((p: { enabled: boolean }) => { enabled = p.enabled }, true),
    mcpSetLimits: save((p: typeof limits) => { perServer = p.max_published_tools_per_server; global = p.max_published_tools_global }),
    mcpSave: save((p: McpSave) => servers.set(p.name, true)),
    mcpDelete: save((p: { name: string }) => servers.delete(p.name))
  }
  return {
    api, saved, switchReply,
    foreignChange() { revision++; global = 91 }
  }
}

let owner: ReturnType<typeof core>
let page: Mounted | undefined
let root: Host
let store: typeof import('../../src/renderer/src/stores/management')
let dialog: typeof import('../../src/renderer/src/dialog').dialog

beforeEach(async () => {
  vi.resetModules()
  owner = core()
  vi.stubGlobal('window', { odin: owner.api })
  vi.stubGlobal('document', { activeElement: null })
  store = await import('../../src/renderer/src/stores/management')
  dialog = (await import('../../src/renderer/src/dialog')).dialog
  page = mount((await import('../../src/renderer/src/views/settings/Mcp.vue')).default)
  root = page.root
  await flush()
  expect(store.management.mcp?.revision).toBe('r1')
})
afterEach(() => {
  owner.switchReply.release()
  page?.unmount()
  page = undefined
  vi.unstubAllGlobals()
})

const input = (id: string) => root.findAll((node) => node.props.id === id)[0]!
function click(button: Host) {
  expect(button.props.disabled).not.toBe(true)
  button.fire('click')
}

async function open(draft: Draft) {
  if (draft === 'limits') {
    input('mcp-limit-server').type('17')
    input('mcp-limit-global').type('65')
  } else if (draft === 'Remove') {
    click(root.named('More actions for files'))
    await flush()
    click(root.named('Remove files…'))
    await flush()
    expect(dialog.current?.message).toContain('files')
  } else {
    click(draft === 'Add' ? root.button('Add server') : root.named('Edit files'))
    await flush()
    const fields = root.find('dialog')!.findAll((node) => node.tag === 'input')
    if (draft === 'Add') fields[0]!.type('search')
    fields[draft === 'Add' ? 1 : 0]!.type('uvx')
  }
  await flush()
}

function submit(draft: Draft) {
  if (draft === 'Remove') dialog.current!.resolve(true)
  else if (draft === 'limits') click(root.button('Save limits'))
  else click(root.named(draft === 'Add' ? 'Add server (MCP)' : 'Save MCP server files'))
}

async function startSwitch(kind: 'server' | 'global') {
  const server = kind === 'server'
  input(server ? 'mcp-enabled-docs' : 'mcp-enabled').fire('change', { target: { checked: false } })
  await flush()
  const method = server ? owner.api.mcpSetEnabled : owner.api.mcpSetGlobalEnabled
  expect(method).toHaveBeenCalledExactlyOnceWith({ ...(server ? { name: 'docs' } : {}), enabled: false, expected_revision: 'r1' })
  expect(store.management.mcp?.revision).toBe('r1')
}

function expectSaved(draft: Draft) {
  const { mcpSetLimits, mcpSave, mcpDelete } = owner.api
  const method = draft === 'limits' ? mcpSetLimits : draft === 'Remove' ? mcpDelete : mcpSave
  const payload = { ...drafts[draft], expected_revision: 'r2' }
  expect(method).toHaveBeenCalledExactlyOnceWith(payload)
  expect(owner.saved).toEqual([payload])
  expect(store.management.mcp?.revision).toBe('r3')
  expect(root.find('dialog')).toBeUndefined()
  if (draft === 'limits') expect(input('mcp-limit-server').value).toBe('')
  if (draft === 'Remove') expect(root.textContent()).not.toContain('files')
}

for (const kind of ['server', 'global'] as const) {
  describe(`own MCP ${kind} switch`, () => {
    for (const draft of ['limits', ...forms] as const) {
      it.each(['before', 'after'])(`${draft}: accepts the first submission %s the switch reply`, async (when) => {
        // Type before switching. Open modals only after switching, while its reply is pending.
        if (draft === 'limits') await open(draft)
        await startSwitch(kind)
        if (draft !== 'limits') await open(draft)
        if (when === 'before') {
          submit(draft)
          await flush()
        }
        owner.switchReply.release()
        await flush()
        if (when === 'after') {
          expect(store.management.mcp?.revision).toBe('r2')
          submit(draft)
          await flush()
        }
        expectSaved(draft)
      })
    }
  })
}

it('opens Edit while the switch receipt is refreshing the settings schema', async () => {
  const { settings } = await import('../../src/renderer/src/stores/settings')
  settings.meta = { revision: 'r1', fields: [], schema_version: 1,
    status: { counts: {}, desired_revision: 'r1', effective_revision: null } }
  const read = gate()
  const settingsSchema = vi.fn(async () => {
    const { result } = await owner.api.mcpStatus()
    await read.wait
    return { ok: true, result: { ...settings.meta, revision: result.revision } }
  })
  Object.assign(owner.api, { settingsSchema })
  await startSwitch('server')
  owner.switchReply.release()
  await flush()
  expect(settingsSchema).toHaveBeenCalledOnce()
  await open('Edit')
  submit('Edit')
  read.release()
  await flush()
  await flush()
  expectSaved('Edit')
  expect(settings.meta?.revision).toBe('r3')
})

async function refreshForeign() {
  owner.foreignChange()
  await store.loadMcp()
  await flush()
  expect(input('mcp-limit-global').props.placeholder).toBe('91')
}

function expectRefused(draft: Draft) {
  expect(owner.saved).toEqual([])
  expect(root.textContent()).toMatch(/settings changed|changed elsewhere|out of date/i)
  if (draft === 'Add' || draft === 'Edit') expect(root.find('dialog')).toBeDefined()
  if (draft === 'Remove') expect(root.named('Edit files')).toBeDefined()
  if (draft === 'limits') expect(String(input('mcp-limit-global').value)).toBe('65')
}

describe('a refreshed foreign revision is not our own switch receipt', () => {
  for (const draft of forms) {
    it.each(['alone', 'after our switch'])(`${draft}: refuses a foreign change after opening (%s)`, async (order) => {
      if (order === 'after our switch') await startSwitch('server')
      await open(draft)
      if (order === 'after our switch') {
        owner.switchReply.release()
        await flush()
        expect(store.management.mcp?.revision).toBe('r2')
      }
      await refreshForeign()
      submit(draft)
      await flush()
      expectRefused(draft)
    })
  }

  it('limits: binds at Save, not when typing began', async () => {
    await open('limits')
    await refreshForeign()
    submit('limits')
    await flush()
    expectSaved('limits')
  })

  it('limits: rejects a foreign edit between Save and core validation without retrying', async () => {
    await open('limits')
    const validate = gate()
    const write = owner.api.mcpSetLimits.getMockImplementation()!
    owner.api.mcpSetLimits.mockImplementationOnce(async (params) => {
      await validate.wait
      return write(params)
    })
    submit('limits')
    await flush()
    await refreshForeign()
    validate.release()
    await flush()
    expect(owner.api.mcpSetLimits).toHaveBeenCalledExactlyOnceWith({ ...limits, expected_revision: 'r1' })
    expectRefused('limits')
  })

  it('limits: refuses a foreign refresh after Save while the switch reply is outstanding', async () => {
    await open('limits')
    await startSwitch('server')
    submit('limits')
    await flush()
    await refreshForeign()
    owner.switchReply.release()
    await flush()
    expectRefused('limits')
    expect(store.management.mcp?.revision).toBe('r3')
  })
})
