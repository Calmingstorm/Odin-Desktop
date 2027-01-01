import { describe, expect, it } from 'vitest'
import { MANAGEMENT } from '../src/shared/api'
import {
  MANAGEMENT_SCHEMAS,
  attachPathsSchema,
  controlSchema,
  conversationRevisionSchema,
  createConversationSchema,
  deleteConversationSchema,
  editLeafSchema,
  imageIntentSchema,
  parseRequest,
  searchSchema,
  setAppearanceSchema,
  steerSchema,
  submitSchema,
  updateConversationSchema
} from '../src/main/schemas'

const uuid = '0b6f1c1e-9a3e-4a8e-9d43-2f1f0c7d5a10'

describe('bridge request validation', () => {
  it('accepts title generation only as an explicit revision-bound change', () => {
    const generate = { command_id: uuid, id: 'c1', expected_rev: 5, generate_title: true }
    expect(updateConversationSchema.parse(generate)).toEqual(generate)
    for (const other of [{ generate_title: false }, { generate_title: 1 }, { title: 'Other' }, { archived: false }, { temporary: false }]) {
      expect(updateConversationSchema.safeParse({ ...generate, ...other }).success).toBe(false)
    }
  })

  it('only creates temporary chats explicitly and separates cleanup from reset', () => {
    const create = { command_id: uuid, title: 'New chat' }
    const target = { command_id: uuid, id: 'c1', expected_rev: 1 }
    for (const temporary of [true, false]) {
      expect(createConversationSchema.parse({ ...create, temporary })).toEqual({ ...create, temporary })
    }
    const keep = { ...target, temporary: false }
    const cleanup = { ...target, temporary_only: true }
    expect(updateConversationSchema.parse(keep)).toEqual(keep)
    expect(deleteConversationSchema.parse(cleanup)).toEqual(cleanup)
    expect(deleteConversationSchema.parse(target)).toEqual(target)
    expect(conversationRevisionSchema.safeParse(cleanup).success).toBe(false)
    expect(updateConversationSchema.safeParse({ ...target, temporary: true }).success).toBe(false)
    expect(deleteConversationSchema.safeParse({ ...target, temporary_only: false }).success).toBe(false)
    for (const value of [0, 1, 'true', 'false', null]) {
      expect(createConversationSchema.safeParse({ ...create, temporary: value }).success).toBe(false)
      expect(updateConversationSchema.safeParse({ ...target, temporary: value }).success).toBe(false)
      expect(deleteConversationSchema.safeParse({ ...target, temporary_only: value }).success).toBe(false)
    }
    expect(createConversationSchema.safeParse({ ...create, temporary: true, expires: 1 }).success).toBe(false)
    expect(deleteConversationSchema.safeParse({ ...cleanup, force: true }).success).toBe(false)
  })

  it('accepts real revision-bound MCP inputs through only their named schemas', () => {
    const inputs = {
      mcpSave: { name: 'harmless', command: '/bin/true' },
      mcpSetEnabled: { name: 'harmless', enabled: false },
      mcpDelete: { name: 'harmless' }, mcpReconnect: { name: 'harmless' }, mcpRefreshTools: { name: 'harmless' },
      mcpSetGlobalEnabled: { enabled: false }, mcpSetLimits: { max_published_tools_global: 5 }
    } as const
    for (const [name, input] of Object.entries(inputs)) {
      const schema = MANAGEMENT_SCHEMAS[name as keyof typeof inputs]
      expect(parseRequest(schema, { ...input, expected_revision: 'revision-1' }).ok).toBe(true)
      expect(parseRequest(schema, { ...input, expected_revision: '' }).ok).toBe(false)
      expect(parseRequest(schema, { ...input, expected_revision: 'revision-1', rpc: 'other.method' }).ok).toBe(false)
    }
    expect(parseRequest(MANAGEMENT_SCHEMAS.mcpSave, { name: 'harmless', create: true, command: '/bin/true' }).ok).toBe(true)
  })

  it('binds startup cancellation to one named attempt, not a settings revision', () => {
    const schema = MANAGEMENT_SCHEMAS.mcpCancelStart
    const attempt = { name: 'local', startup_id: uuid }
    expect(parseRequest(schema, attempt)).toEqual({ ok: true, value: attempt })
    expect(parseRequest(schema, { name: 'local' }).ok).toBe(false)
    expect(parseRequest(schema, { ...attempt, startup_id: '' }).ok).toBe(false)
    expect(parseRequest(schema, { ...attempt, expected_revision: '1' }).ok).toBe(false)
  })

  it('accepts real reconcile without adding a fixture acknowledgment requirement', () => {
    const input = { session_id: 'retained-session', generation: 3 }
    expect(parseRequest(MANAGEMENT_SCHEMAS.computerReconcile, input)).toEqual({ ok: true, value: input })
    expect(parseRequest(MANAGEMENT_SCHEMAS.computerReconcile, { ...input, acknowledgment: 'legacy fixture' }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.computerReconcile, { ...input, operation: 'input' }).ok).toBe(false)
  })

  it('accepts revision-bound dependent model policy without admitting unrelated changes', () => {
    const base = { method: 'models.main.set', params: { model: 'gpt-6-luna', expected_revision: 'rev-1' } }
    expect(parseRequest(editLeafSchema, base).ok).toBe(true)
    expect(parseRequest(editLeafSchema, { ...base, params: { ...base.params, reasoning_effort: 'high' } }).ok).toBe(true)
    expect(parseRequest(editLeafSchema, { method: 'models.agents.set', params: { model: 'auto', auto_model_allowlist: ['codex:gpt-6-luna'], thinking_mode: null, expected_revision: 'rev-1' } }).ok).toBe(true)
    expect(parseRequest(editLeafSchema, { ...base, params: { reasoning_effort: 'high' } }).ok).toBe(false)
    expect(parseRequest(editLeafSchema, { ...base, params: { ...base.params, other: true } }).ok).toBe(false)
    expect(parseRequest(editLeafSchema, { ...base, params: { ...base.params, expected_revision: 2 } }).ok).toBe(false)
  })
  it('accepts a well-formed submission', () => {
    const r = parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1', text: 'hi' })
    expect(r.ok).toBe(true)
  })

  it('carries a voice note flag on an attachment, and only as true or false', () => {
    const note = (voice_note: unknown) => parseRequest(submitSchema, {
      client_submission_id: uuid, conversation_id: 'c_1', text: '', attachments: [{ ref: 'a_1', add_to_knowledge: false, voice_note }]
    }).ok
    expect(note(true)).toBe(true)
    expect(note(false)).toBe(true)
    expect(note('yes')).toBe(false)
    expect(note(1)).toBe(false)
  })

  it('refuses unknown fields, bad IDs and oversized text', () => {
    expect(parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1', text: 'hi', extra: 1 }).ok).toBe(false)
    expect(parseRequest(submitSchema, { client_submission_id: 'not-a-uuid', conversation_id: 'c_1', text: 'hi' }).ok).toBe(false)
    expect(parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: '../etc', text: 'hi' }).ok).toBe(false)
    // As on Discord, a message may be only attachments, but never nothing at all.
    const attachment = { ref: 'a_1', add_to_knowledge: false }
    expect(parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1', text: '', attachments: [attachment] }).ok).toBe(true)
    expect(parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1', text: '  ' }).ok).toBe(false)
    // The core's attachments_per_turn decides how many go with a message; the bridge only bounds the frame.
    expect(parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1', text: 'hi', attachments: Array(11).fill(attachment) }).ok).toBe(true)
    expect(parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1', text: 'hi', attachments: Array(1001).fill(attachment) }).ok).toBe(false)
    expect(parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1', text: 'x'.repeat(32_001) }).ok).toBe(false)
  })

  it('binds controls to an exact request and generation', () => {
    const base = { control_command_id: uuid, conversation_id: 'c_1', request_id: 'r_1', generation: 1 }
    expect(parseRequest(controlSchema, base).ok).toBe(true)
    expect(parseRequest(controlSchema, { ...base, generation: 0 }).ok).toBe(false)
    expect(parseRequest(controlSchema, { ...base, generation: -1 }).ok).toBe(false)
    expect(parseRequest(controlSchema, { control_command_id: uuid, conversation_id: 'c_1' }).ok).toBe(false)
  })

  it('caps steer text at Odin’s 4,000-character limit', () => {
    const base = { control_command_id: uuid, conversation_id: 'c_1', request_id: 'r_1', generation: 1 }
    expect(parseRequest(steerSchema, { ...base, text: 'x'.repeat(4_000) }).ok).toBe(true)
    expect(parseRequest(steerSchema, { ...base, text: 'x'.repeat(4_001) }).ok).toBe(false)
  })

  it('takes one of the three theme choices and nothing else', () => {
    for (const appearance of ['system', 'dark', 'light']) {
      expect(parseRequest(setAppearanceSchema, { appearance })).toEqual({ ok: true, value: { appearance } })
    }
    for (const raw of [{ appearance: 'Dark' }, { appearance: 'auto' }, { appearance: true }, {}, { appearance: 'dark', path: '/tmp/x' }, null]) {
      expect(parseRequest(setAppearanceSchema, raw).ok).toBe(false)
    }
  })

  it('reports where a request was invalid', () => {
    const r = parseRequest(submitSchema, { client_submission_id: uuid, conversation_id: 'c_1' })
    expect(r.ok).toBe(false)
    if (!r.ok) expect(r.error).toMatchObject({ code: 'bad_request', disposition: 'rejected' })
  })
})

describe('review round 1: no limits Odin does not have', () => {
  it('accepts a search query longer than 500 characters (D17)', () => {
    expect(parseRequest(searchSchema, { query: 'x'.repeat(501) }).ok).toBe(true)
  })

  it('puts no count of its own on dropped or pasted files: the core announces the limit (D17)', () => {
    const paths = Array.from({ length: 21 }, (_, i) => `/home/user/file-${i}.txt`)
    expect(parseRequest(attachPathsSchema, { paths }).ok).toBe(true)
    expect(parseRequest(attachPathsSchema, { paths: Array.from({ length: 1001 }, (_, i) => `/f${i}`) }).ok).toBe(true)
  })

  it('puts no character cap on a search query: only the frame limit bounds it (D17)', () => {
    expect(parseRequest(searchSchema, { query: 'x'.repeat(200_001) }).ok).toBe(true)
  })

  it('requires the window to name each conversation command', () => {
    expect(parseRequest(createConversationSchema, { title: 'Chat' }).ok).toBe(false)
    expect(parseRequest(createConversationSchema, { command_id: crypto.randomUUID(), title: 'Chat' }).ok).toBe(true)
  })
})

describe('management methods', () => {
  it('accepts the list alias suffix even when the original name filled the old IPC limit', () => {
    for (const schema of [MANAGEMENT_SCHEMAS.listsGet, MANAGEMENT_SCHEMAS.listsDelete]) {
      const request = { name: `${'a'.repeat(200)} (2)` }
      expect(schema.parse(request)).toEqual(request)
      const scoped = { ...request, list_name: 'a'.repeat(200), scope: 'personal' }
      expect(schema.parse(scoped)).toEqual(scoped)
      expect(schema.safeParse({ ...request, scope: 'personal' }).success).toBe(false)
      expect(schema.safeParse({ name: '' }).success).toBe(false)
    }
  })

  it('give every bridge method its own channel, one core method and its own strict schema', () => {
    const names = Object.keys(MANAGEMENT)
    expect(Object.keys(MANAGEMENT_SCHEMAS).sort()).toEqual([...names].sort())
    expect(new Set(names.map((n) => MANAGEMENT[n as keyof typeof MANAGEMENT].channel)).size).toBe(names.length)
    for (const name of names) {
      // An unknown field never reaches the core.
      expect(parseRequest(MANAGEMENT_SCHEMAS[name as keyof typeof MANAGEMENT_SCHEMAS], { surprise: true }).ok).toBe(false)
    }
  })

  it("follows Odin's bounds: skill names up to 100 characters, MCP server names as Odin's manager accepts them", () => {
    expect(parseRequest(MANAGEMENT_SCHEMAS.skillsGet, { name: 'a skill with spaces' }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.skillsGet, { name: 'x'.repeat(101) }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.skillsSave, { name: 's', code: 'x'.repeat(50_000), create: true }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.mcpDelete, { name: '_Lmms2' }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.mcpDelete, { name: '2lmms' }).ok).toBe(false)
  })
})

describe('review round 2: image-model intent', () => {
  it('takes follow or pin for the two image leaves, bound to a revision, and nothing else', () => {
    expect(parseRequest(imageIntentSchema, { expected_revision: 'r', operations: { image_model: 'pin' } }).ok).toBe(true)
    expect(parseRequest(imageIntentSchema, { expected_revision: 'r', operations: {} }).ok).toBe(false)
    expect(parseRequest(imageIntentSchema, { expected_revision: 'r', operations: { image_model: 'lock' } }).ok).toBe(false)
    expect(parseRequest(imageIntentSchema, { expected_revision: 'r', operations: { quality: 'pin' } }).ok).toBe(false)
    expect(parseRequest(imageIntentSchema, { operations: { outer_model: 'follow' } }).ok).toBe(false)
  })
})

describe('hosts and schedules bridge methods', () => {
  it('imports only a named existing host, without accepting trust overrides or activation fields', () => {
    expect(parseRequest(MANAGEMENT_SCHEMAS.hostsImportLegacy, { alias: 'old-host' }).ok).toBe(true)
    for (const request of [{}, { alias: '' }, { alias: 'a'.repeat(65) }, { alias: 'old-host', tested: true }, { alias: 'old-host', trust_mode: 'tofu' }, { alias: 'old-host', token: 'x' }]) {
      expect(parseRequest(MANAGEMENT_SCHEMAS.hostsImportLegacy, request).ok).toBe(false)
    }
  })
  it("takes a new host only under Odin's alias, user and fingerprint rules", () => {
    const host = { alias: 'gpu_box', address: '10.0.0.9', ssh_user: 'odin', trust_mode: 'pinned', expected_fingerprints: ['SHA256:' + 'A'.repeat(43)] }
    expect(parseRequest(MANAGEMENT_SCHEMAS.hostsPrepare, host).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.hostsPrepare, { ...host, alias: '-gpu' }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.hostsPrepare, { ...host, ssh_user: 'a b' }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.hostsPrepare, { ...host, expected_fingerprints: ['MD5:aa'] }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.hostsPrepare, { ...host, trust_mode: 'legacy' }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.hostsSettings, { default_host: '' }).ok).toBe(true)
  })

  it('takes Windows SSH account names without relaxing POSIX or shortening Unicode names', () => {
    const accepts = (ssh_user: string, os: string) => parseRequest(MANAGEMENT_SCHEMAS.hostsPrepare, {
      alias: 'pc', address: 'pc.example.invalid', trust_mode: 'pinned', os, ssh_user
    }).ok
    for (const os of ['linux', 'macos', 'windows']) expect(accepts('build-', os)).toBe(true)
    for (const user of ['Zoë Müller', 'DOMAIN/ops', 'DOMAIN\\Zoë Müller', '用户', '𐐀'.repeat(64)]) {
      expect(accepts(user, 'windows')).toBe(true)
      expect(accepts(user, 'linux')).toBe(false)
      expect(accepts(user, 'macos')).toBe(false)
    }
    for (const user of ['-opt', 'a@b', '/ops', 'a\\b\\c', 'a;b', 'a\nb', '𐐀'.repeat(65)]) {
      expect(accepts(user, 'windows')).toBe(false)
    }
  })

  it('names the action when a schedule is created, and never when it is changed', () => {
    expect(parseRequest(MANAGEMENT_SCHEMAS.schedulesSave, { description: 'x', action: 'check', cron: '0 9 * * *' }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.schedulesSave, { description: 'x', action: 'digest', channel_id: 'c1', cron: '0 9 * * *' }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.schedulesSave, { id: 'ab12cd34', description: 'y', paused: true }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.schedulesSave, { id: 'ab12cd34', action: 'reminder' }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.schedulesSave, { description: 'x', paused: true }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.schedulesSave, { description: 'x'.repeat(501) }).ok).toBe(false)
  })
})

describe('personality, state and records bridge methods', () => {
  it('take only their own fields, within bounds', () => {
    expect(parseRequest(MANAGEMENT_SCHEMAS.memorySet, { scope: 'global', key: 'k', value: { nested: [1, 'two'] } }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.memorySet, { scope: 'global', key: '', value: 'x' }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.memoryBulkDelete, { entries: [] }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.knowledgeRestore, { source: 'a', version: 0 }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.knowledgeRestore, { source: 'a', version: -1 }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.logsSearch, { level: 'debug' }).ok).toBe(false)
    expect(parseRequest(MANAGEMENT_SCHEMAS.computerReconcile, { session_id: 's', generation: 3, acknowledgment: 'ACKNOWLEDGE UNVERIFIED CLEANUP s' }).ok).toBe(true)
    expect(parseRequest(MANAGEMENT_SCHEMAS.personalitySet, { preset: 'odin', surprise: 1 }).ok).toBe(false)
  })
})

