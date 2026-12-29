// The settings menu's management sections: built-in tools, skills and MCP servers, each in the shape of the Odin route
// it maps to (protocol.md, Management domains). Every action says what the core answered.
import { reactive } from 'vue'
import { odin } from '../bridge'
import type {
  McpSave,
  McpServer,
  McpMutationOutcome,
  McpStatus,
  McpTool,
  Result,
  SkillDetail,
  SkillSummary,
  SkillValidation,
  ToolInventory,
  ToolTimeouts
} from '../../../shared/api'
import { adoptSkill, type Loaded, type SkillEditor } from '../skill-editor'
import { isUnknownOutcome, onLateReceipt } from '../store'
import { busy } from './locks'
import { isUnavailable, settingsResultMessage as resultMessage } from '../capability'
import { aheadOfSaves, followOwn, loadSettings, settings, settingsCommand } from './settings'

type Resource = 'tools' | 'timeouts' | 'skills' | 'mcp'
const FEATURES: Record<Resource, string> = { tools: 'Tool management', timeouts: 'Tool timeout management', skills: 'Skill management', mcp: 'MCP management' }

export const management = reactive({
  tools: null as ToolInventory | null,
  timeouts: null as ToolTimeouts | null,
  skills: [] as SkillSummary[],
  /** The skill editor: an existing skill, or a new one with a name of its own. */
  editor: null as SkillEditor | null,
  /** The detail read for the editor's skill, its settings as edited, and what validation or a test said about it. */
  skill: null as SkillDetail | null,
  skillConfig: {} as Record<string, unknown>,
  validation: null as SkillValidation | null,
  testResult: null as { result: string; is_error: boolean } | null,
  skillTestUnavailable: false,
  mcp: null as McpStatus | null,
  mcpTools: {} as Record<string, McpTool[] | undefined>,
  /** What the last action on each thing did, by key: `tool:<name>`, `skill:<name>`, `mcp:<name>` or a section. */
  notes: {} as Record<string, string | undefined>,
  /** Shared with the work list, which acts on schedules too. */
  busy,
  unavailable: { tools: false, timeouts: false, skills: false, mcp: false },
  errors: { tools: '', timeouts: '', skills: '', mcp: '' },
  error: ''
})

export function failure(result: Result<unknown>): string {
  return result.ok ? '' : result.error.message
}

function resourceFor(key: string): Resource | undefined {
  if (key.startsWith('tool:')) return 'tools'
  if (key === 'timeouts') return 'timeouts'
  if (key.startsWith('skill:') || key.startsWith('skill-config:')) return 'skills'
  if (key === 'mcp' || key === 'mcp-limits' || key.startsWith('mcp:')) return 'mcp'
  return undefined
}

/** A refused read invalidates returned core data, not shared locks or unanswered commands. */
function refuse(resource: Resource): void {
  management.unavailable[resource] = true
  management.errors[resource] = ''
  management.error = ''
  for (const key of Object.keys(management.notes)) {
    if (resourceFor(key) === resource && !management.busy[key]) delete management.notes[key]
  }
  if (resource === 'tools') management.tools = null
  if (resource === 'timeouts') management.timeouts = null
  if (resource === 'skills') {
    management.skills = []
    // Keep the local code draft, but never offer it as a loaded, editable core skill while refused.
    editorEpoch += 1
    skillAsked += 1
    // Keep the code baseline so a later detail read still recognizes unsaved code. Cleared config adopts fresh data.
    if (loaded) loaded = { ...loaded, config: '{}' }
    management.skill = null
    management.skillConfig = {}
    management.validation = null
    management.testResult = null
  }
  if (resource === 'mcp') {
    mcpToolsEpoch += 1
    management.mcp = null
    management.mcpTools = {}
  }
}

function readResult(resource: Resource, result: Result<unknown>): boolean {
  if (!result.ok && isUnavailable(result.error)) {
    refuse(resource)
    return false
  }
  management.errors[resource] = resultMessage(result, FEATURES[resource])
  management.error = management.errors[resource]
  if (result.ok) management.unavailable[resource] = false
  return result.ok
}

/** Commands that never answered, by ID: each keeps its thing busy until its late receipt settles it. */
const uncertain = new Map<string, { key: string; done: (answer: unknown) => string; refresh?: () => Promise<void>; localRefusal?: boolean }>()

/**
 * Runs one action at a time per key, notes what the core said, then refreshes what it changed. A command with no
 * answer keeps its key busy, and is never sent again under a new ID; its late receipt settles it as an answer would.
 */
export async function act<T>(key: string, run: () => Promise<Result<T>>, done: (answer: T) => string, refresh?: () => Promise<void>, localRefusal = false): Promise<boolean> {
  const resource = resourceFor(key)
  if (resource && management.unavailable[resource]) return false
  if (management.busy[key]) return false
  management.busy[key] = true
  const result = await run()
  if (!result.ok && isUnknownOutcome(result.error) && result.error.command_id) {
    uncertain.set(result.error.command_id, { key, done: done as (answer: unknown) => string, refresh, localRefusal })
    management.notes[key] = "Waiting for Odin to confirm. It's never sent twice."
    return false
  }
  management.busy[key] = false
  if (!result.ok && isUnavailable(result.error) && resource && !localRefusal) {
    refuse(resource)
    return false
  }
  management.notes[key] = result.ok ? done(result.result) : failure(result)
  if (refresh) await refresh()
  return result.ok
}

onLateReceipt((receipt) => {
  const pending = uncertain.get(receipt.id)
  if (!pending || (!receipt.settled.ok && isUnknownOutcome(receipt.settled.error))) return
  uncertain.delete(receipt.id)
  management.busy[pending.key] = false
  const resource = resourceFor(pending.key)
  if (!receipt.settled.ok && isUnavailable(receipt.settled.error) && pending.localRefusal && resource === 'skills') {
    management.skillTestUnavailable = true
  }
  if (!receipt.settled.ok && isUnavailable(receipt.settled.error) && resource && !pending.localRefusal) {
    refuse(resource)
    return
  }
  management.notes[pending.key] = receipt.settled.ok ? pending.done(receipt.settled.result) : receipt.settled.error.message
  void pending.refresh?.()
})

// ---- Tools -----------------------------------------------------------------------------------------------------------

/**
 * Reads and switches each answer with the whole tool inventory. The core handles them in the order they are sent, so
 * an answer is shown only if its request came after the one already shown.
 */
let inventorySent = 0
let inventoryShown = 0
let timeoutSent = 0
let timeoutShown = 0

function showInventory(sent: number, inventory: ToolInventory): void {
  if (sent < inventoryShown) return
  inventoryShown = sent
  management.tools = inventory
  management.unavailable.tools = false
}

export async function loadTools(): Promise<void> {
  const sent = ++inventorySent
  const timeout = ++timeoutSent
  const [tools, timeouts] = await Promise.all([odin.toolsList({}), odin.toolsTimeoutsGet({})])
  if (sent >= inventoryShown) {
    inventoryShown = sent
    if (readResult('tools', tools) && tools.ok) showInventory(sent, tools.result)
  }
  if (timeout >= timeoutShown) {
    timeoutShown = timeout
    if (readResult('timeouts', timeouts) && timeouts.ok) management.timeouts = timeouts.result
  }
}

export async function setToolEnabled(name: string, enabled: boolean): Promise<void> {
  let sent: number
  await act(`tool:${name}`, () => aheadOfSaves(() => {
    sent = ++inventorySent
    return odin.toolsSetEnabled({ name, enabled })
  }), (inventory) => {
    showInventory(sent, inventory)
    if (!enabled) return 'Off: Odin no longer sees this tool.'
    const state = inventory.tools.find((tool) => tool.name === name)?.state
    if (state === 'available') return 'On.'
    if (state === 'global_disabled') return 'Enabled, but tools are globally off.'
    return 'Enabled, but unavailable in this runtime.'
  })
}

export async function saveTimeouts(change: { default_timeout?: number; overrides?: Record<string, number> }): Promise<boolean> {
  let sent: number
  return act('timeouts', () => aheadOfSaves(() => {
    sent = ++timeoutSent
    return odin.toolsTimeoutsSet(change)
  }), (timeouts) => {
    if (sent >= timeoutShown) {
      timeoutShown = sent
      management.timeouts = timeouts
    }
    return 'Saved. New calls use them; calls already running keep theirs.'
  })
}

// ---- Skills ----------------------------------------------------------------------------------------------------------

let skillsRead = 0

export async function loadSkills(): Promise<void> {
  const mine = ++skillsRead
  const [result, core] = await Promise.all([
    odin.skillsList({}),
    typeof odin.status === 'function' ? odin.status() : Promise.resolve(null)
  ])
  if (mine !== skillsRead) return
  if (core?.ok) management.skillTestUnavailable = !core.result.capabilities.includes('skills.test')
  if (readResult('skills', result) && result.ok) management.skills = result.result
}

/** Each time the editor is given to another skill, a new one or nothing. Work begun for an earlier one stays there. */
let editorEpoch = 0
/** The selected skill, even while its detail is loading and the previous editor is still visible. */
let editorTarget: string | null = null
/** Each read of a skill's detail: only the newest is shown. */
let skillAsked = 0
/** What the editor last loaded, so a reread replaces only what the user hasn't changed since. */
let loaded: Loaded | null = null

export async function openSkill(name: string): Promise<void> {
  if (management.unavailable.skills) return
  editorEpoch += 1
  editorTarget = name
  await readSkill(name)
}

/** Reads a skill into the editor, keeping what the user changed in it since the last load. */
async function readSkill(name: string): Promise<void> {
  const mine = ++skillAsked
  management.validation = null
  management.testResult = null
  const result = await odin.skillsGet({ name })
  if (mine !== skillAsked) return
  if (!result.ok && isUnavailable(result.error)) {
    refuse('skills')
    return
  }
  if (!result.ok) {
    management.notes[`skill:${name}`] = result.error.message
    return
  }
  editorTarget = name
  management.unavailable.skills = false
  management.errors.skills = ''
  const adopted = adoptSkill(management.editor, loaded, JSON.stringify(management.skillConfig), result.result)
  management.skill = result.result
  management.editor = adopted.editor
  if (adopted.replaceConfig) management.skillConfig = { ...result.result.config }
  loaded = adopted.loaded
}

export function newSkill(code: string): void {
  if (management.unavailable.skills) return
  closeSkill()
  management.editor = { name: '', code, create: true }
}

export function closeSkill(): void {
  editorEpoch += 1
  skillAsked += 1
  loaded = null
  management.editor = null
  management.skill = null
  management.skillConfig = {}
  management.validation = null
  management.testResult = null
}

export async function validateSkill(code: string): Promise<SkillValidation | null> {
  if (management.unavailable.skills) return null
  const result = await odin.skillsValidate({ code })
  if (!result.ok && isUnavailable(result.error)) {
    refuse('skills')
    return null
  }
  management.validation = result.ok ? result.result : { valid: false, errors: [failure(result)], warnings: [], metadata: null, definition_keys: [] }
  return result.ok ? result.result : null
}

/**
 * Creates or updates the editor's skill. A new one is validated first, so its problems show before anything is saved.
 * Once saved, now or by a late receipt, the skill is read back into the editor if the editor still holds it.
 */
export async function saveSkill(): Promise<boolean> {
  const draft = management.editor
  const name = draft?.name.trim()
  if (!draft || !name) return false
  const { code, create } = draft
  const epoch = editorEpoch
  return act(`skill:${name}`, async () => {
    // Reserve the action before validation, not just before the write: a second Create must not lend its unsent
    // code to the first one's loaded baseline.
    const report = await validateSkill(code)
    if (!report?.valid) return { ok: false, error: { code: 'validation', message: management.validation?.errors.join('\n') || 'Skill validation failed.' } }
    // Only a write admitted by act establishes a new skill's baseline. Later typing stays through readback.
    if (create && epoch === editorEpoch) loaded = { name, code, config: JSON.stringify(management.skillConfig) }
    return odin.skillsSave({ name, code, create })
  }, (answer) => {
    if (epoch === editorEpoch && management.editor?.name.trim() === name && (create || editorTarget === name)) void readSkill(name)
    return answer.result
  }, loadSkills)
}

export async function testSkill(name: string): Promise<void> {
  management.testResult = null
  if (management.skillTestUnavailable) return
  await act(`skill:${name}`, async () => {
    const answer = await odin.skillsTest({ name })
    if (!answer.ok && isUnavailable(answer.error)) management.skillTestUnavailable = true
    return answer
  }, (answer) => {
    management.testResult = answer
    return answer.is_error ? 'The test run failed.' : 'Ran with empty input.'
  }, loadSkills, true)
}

/** The core's reply is Odin's tool text ("Use enable_skill…"); here the switch is the control. */
export async function setSkillEnabled(name: string, enabled: boolean): Promise<void> {
  await act(`skill:${name}`, () => odin.skillsSetEnabled({ name, enabled }),
    () => (enabled ? 'Turned on.' : "Turned off. Odin can't use it until it's turned on again."), loadSkills)
}

/** Once deleted, now or by a late receipt, the editor closes if it shows that skill. */
export async function deleteSkill(name: string): Promise<void> {
  await act(`skill:${name}`, () => odin.skillsDelete({ name }), (answer) => {
    if (management.editor && !management.editor.create && management.editor.name === name) closeSkill()
    return answer.result
  }, loadSkills)
}

/** Once saved, the skill is read back into the editor if the editor still holds it. */
export async function saveSkillConfig(name: string, config: Record<string, unknown>): Promise<boolean> {
  const epoch = editorEpoch
  return act(`skill-config:${name}`, () => odin.skillsConfigSet({ name, config }), () => {
    if (epoch === editorEpoch && editorTarget === name) void readSkill(name)
    return 'Saved.'
  })
}

// ---- MCP servers -----------------------------------------------------------------------------------------------------

/**
 * Reads, switches and limits each answer with the whole MCP status. The core handles them in the order they are sent,
 * so a status is shown only if its request came after the one already shown.
 */
let mcpSent = 0
let mcpShown = 0
let mcpToolsEpoch = 0

function showMcp(sent: number, status: McpStatus): void {
  if (sent < mcpShown) return
  if (management.mcp?.revision !== status.revision || management.mcp?.enabled !== status.enabled) {
    mcpToolsEpoch += 1
    management.mcpTools = {}
  }
  mcpShown = sent
  management.mcp = status
  management.unavailable.mcp = false
  // MCP shares the profile settings revision. Keep the schema-backed saved
  // fields in this same screen current after management changes, not just rows.
  if (status.revision && settings.meta && status.revision !== settings.meta.revision) void loadSettings()
}

export async function loadMcp(): Promise<void> {
  const sent = ++mcpSent
  const result = await odin.mcpStatus({})
  if (sent < mcpShown) return
  mcpShown = sent
  if (readResult('mcp', result) && result.ok) showMcp(sent, result.result)
}

function mcpOutcome(answer: { state: string; last_error: string }): string {
  // A connecting row will change without another command. A permanent
  // “Now connecting.” note would outlive the attempt.
  if (answer.state === 'connecting') return ''
  return answer.last_error ? `${answer.state}: ${answer.last_error}` : `Now ${answer.state}.`
}

// Drafts opened on the same status share a binding. A poll can replace it for
// new drafts, but only our command's receipt can advance an existing binding.
type McpBinding = { shown?: string; revision?: string }
let shownBinding: McpBinding = {}
export function mcpBinding(): Readonly<McpBinding> {
  const revision = management.mcp?.revision
  if (shownBinding.revision === revision) shownBinding.shown = revision
  else if (shownBinding.shown !== revision) shownBinding = { shown: revision, revision }
  return shownBinding
}

function mcpWrite<T>(run: (revision?: string) => Promise<Result<T>>, binding: McpBinding = mcpBinding()): Promise<Result<T>> {
  if (binding.revision === undefined) return run() // revisionless fixture
  return settingsCommand(async (revision) => {
    const answer = await run(revision)
    if (answer.ok && answer.settings_change?.previous_rev === revision) {
      binding.revision = answer.settings_change.rev
      await followOwn(answer.settings_change)
    }
    return answer
  }, () => binding.revision)
}

/** Bind the currently shown status. Stale bindings are read back, never replayed. */
function mcpBound<T extends object>(change: T): T & { expected_revision?: string } {
  const revision = management.mcp?.revision
  return revision === undefined ? change : { ...change, expected_revision: revision }
}

/** The fixture uses an editor-only create flag; real MCP is an upsert and rejects it. */
export function mcpSaveParams(change: McpSave): McpSave {
  if (management.mcp?.revision === undefined) return change
  const { create: _create, ...params } = change
  return params.expected_revision === undefined ? mcpBound(params) : params
}

function adoptMcpOutcome(sent: number, name: string, answer: McpMutationOutcome): string {
  if (!('servers' in answer)) return mcpOutcome(answer)
  showMcp(sent, answer)
  if (sent >= mcpShown) {
    mcpToolsEpoch += 1
    management.mcpTools = {}
  }
  const server = answer.servers.find((row) => row.name === name)
  return server ? mcpOutcome(server) : 'Removed.'
}

function mcpAction(name: string, run: (revision?: string) => Promise<Result<McpMutationOutcome>>, binding?: McpBinding, removed = false): Promise<boolean> {
  let sent: number
  let refresh = true
  const dispatch = (revision?: string) => {
    sent = ++mcpSent
    return run(revision)
  }
  return act(`mcp:${name}`, () => binding ? mcpWrite(dispatch, binding) : dispatch(), (answer) => {
    refresh = !('servers' in answer)
    const note = adoptMcpOutcome(sent, name, answer)
    return removed ? 'Removed.' : note
  }, async () => { if (refresh) await loadMcp() }, true)
}

/** Odin's per-server switch answers the whole status: show it, and say how the server is now. */
export function setMcpEnabled(name: string, enabled: boolean): Promise<boolean> {
  return mcpAction(name, (expected_revision) => odin.mcpSetEnabled({ name, enabled, expected_revision }), mcpBinding())
}
export const reconnectMcp = (name: string): Promise<boolean> => {
  return mcpAction(name, () => odin.mcpReconnect(mcpBound({ name })))
}
/** Stop only the observed launch, not the saved server or a later attempt with the same name. */
export function cancelMcpStart({ name, startup_id }: McpServer): Promise<boolean> {
  const row = management.mcp?.servers.find((server) => server.name === name)
  if (!startup_id || row?.state !== 'connecting' || row.startup_id !== startup_id) return Promise.resolve(false)
  return mcpAction(name, () => odin.mcpCancelStart({ name, startup_id }))
}
export const refreshMcpTools = (name: string): Promise<boolean> => {
  return mcpAction(name, () => odin.mcpRefreshTools(mcpBound({ name })))
}
export const deleteMcp = (name: string, binding = mcpBinding()): Promise<boolean> => {
  return mcpAction(name, (expected_revision) => odin.mcpDelete({ name, expected_revision }), binding, true)
}

export async function saveMcp(change: McpSave, binding = mcpBinding()): Promise<boolean> {
  if (change.expected_revision !== undefined) binding = { revision: change.expected_revision }
  return mcpAction(change.name, (expected_revision) => odin.mcpSave(mcpSaveParams({ ...change, expected_revision })), binding)
}

export async function loadMcpTools(name: string): Promise<void> {
  if (management.unavailable.mcp) return
  const epoch = mcpToolsEpoch
  const before = management.mcp?.servers.find((row) => row.name === name)
  const result = await odin.mcpTools({ name })
  const after = management.mcp?.servers.find((row) => row.name === name)
  if (epoch !== mcpToolsEpoch || before?.state !== after?.state || before?.startup_id !== after?.startup_id) return
  if (!result.ok && isUnavailable(result.error)) {
    delete management.mcpTools[name]
    management.notes[`mcp:${name}`] = result.error.message
    return
  }
  if (result.ok) management.mcpTools[name] = result.result.tools
  else management.notes[`mcp:${name}`] = result.error.message
}

/** Odin's global switch answers only what it saved, so the status is read again for the servers and their tools. */
export async function setMcpGlobal(enabled: boolean): Promise<void> {
  let sent: number
  let refresh = true
  await act(
    'mcp',
    () => mcpWrite((expected_revision) => {
      sent = ++mcpSent
      return odin.mcpSetGlobalEnabled({ enabled, expected_revision })
    }),
    (answer) => {
      if ('servers' in answer) {
        showMcp(sent, answer)
        refresh = false
        if (answer.enabled && answer.servers.some((server) => server.state === 'connecting')) return 'MCP is on.'
      }
      return answer.enabled ? `MCP is on: ${answer.connected_count} servers connected.` : 'MCP is off: no server runs and no MCP tool is offered.'
    },
    async () => { if (refresh) await loadMcp() },
    true
  )
}

export async function setMcpLimits(limits: { max_published_tools_per_server?: number; max_published_tools_global?: number }): Promise<void> {
  let sent: number
  let refresh = true
  await act('mcp-limits', () => mcpWrite((expected_revision) => {
    sent = ++mcpSent
    return odin.mcpSetLimits({ ...limits, expected_revision })
  }), (status) => {
    showMcp(sent, status)
    refresh = false
    return 'Saved.'
  }, async () => { if (refresh) await loadMcp() }, true)
}
