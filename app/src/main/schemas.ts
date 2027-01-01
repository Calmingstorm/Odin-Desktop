// Shapes of every request the window may make. Anything that doesn't match is refused before it reaches the core.
import { z } from 'zod'
import type { CoreError, ManagementMethod } from '../shared/api'

const coreId = z.string().min(1).max(128).regex(/^[A-Za-z0-9_.:-]+$/)

// Local app actions never accept paths, arguments, configuration or diagnostics.
export const localAppSchema = z.object({}).strict()
export const setupReminderSchema = z.object({ hidden: z.boolean() }).strict()
// Import from Odin: an http(s) address for Odin's API with no credentials in it, and a token used for this call only.
const odinImportUrl = z.string().min(1).max(2048).refine((value) => {
  try {
    const url = new URL(value)
    return (url.protocol === 'http:' || url.protocol === 'https:') && !url.username && !url.password
  } catch {
    return false
  }
}, 'Enter an http:// or https:// address')
const odinImportSource = { url: odinImportUrl, token: z.string().min(1).max(4096), allow_insecure_http: z.boolean().optional() }
export const odinImportPreviewSchema = z.object(odinImportSource).strict()
export const odinImportApplySchema = z
  .object({
    ...odinImportSource,
    picks: z
      .array(z.object({
        category: z.enum(['memory', 'skills', 'mcp', 'personality', 'hosts', 'models']),
        id: z.string().min(1).max(256)
      }).strict())
      .min(1)
      .max(2048)
  })
  .strict()
const runtimeLabel = z.string().min(1).max(100)
/** Project only these fields, even if an owner accidentally supplies extra metadata. */
export const desktopInfoSchema = z.object({
  appVersion: runtimeLabel,
  electronVersion: runtimeLabel,
  chromiumVersion: runtimeLabel,
  nodeVersion: runtimeLabel,
  platform: runtimeLabel,
  architecture: runtimeLabel,
  license: z.literal('MIT'),
  packaged: z.boolean()
})

// Neither notice action accepts a repository, URL, transport, credentials or an update command.
export const releaseNoticeSchema = z.object({}).strict()

/** Fixed safe strings only; strip extra provider/credential data at the main boundary. */
export const firstRunStatusSchema = z.object({
  state: z.enum(['fresh', 'incomplete', 'saved', 'effective-ready', 'degraded']),
  reason: z.enum(['provider_not_configured', 'provider_configuration_incomplete', 'provider_runtime_unavailable', 'provider_identity_not_adopted', 'provider_effective', 'provider_health_degraded', 'provider_health_unknown', 'keyring_unavailable', 'credential_state_unavailable']),
  keyring_unavailable: z.boolean(),
  // Which provider setup is for, and whether its credential is stored: a fixed name and a yes/no, never credential data.
  provider: z.enum(['codex', 'compat', 'ollama']).optional(),
  credential_present: z.boolean().nullable().optional()
})

/** The window names each conversation command, so a lost answer is reconciled by its late receipt, never re-sent. */
export const webhookIngressStatusSchema = z.object({
  reason: z.enum(['closed', 'disabled', 'unconfigured_bind', 'no_eligible_schedule', 'accepting', 'not_bound', 'unavailable']),
  address: z.tuple([z.string(), z.number().int().min(0).max(65535)]).rest(z.union([z.number(), z.string()])).nullable(),
  eligible_schedules: z.number().int().nonnegative(),
  unknown_deliveries: z.number().int().nonnegative()
})

/** Retained scheduler conditions, including GitLab even though ingress is unavailable for it. */
export const scheduleTriggerSchema = z.object({
  source: z.enum(['generic', 'github', 'gitea', 'gitlab', '']).nullable().optional(),
  event: z.string().nullable().optional(),
  repo: z.string().nullable().optional()
}).strict().refine((value) => Object.values(value).some(Boolean), 'Trigger must have at least one condition')

const commandId = z.uuid()

export const createConversationSchema = z
  .object({
    command_id: commandId,
    title: z.string().trim().min(1).max(200).optional(),
    parent_id: coreId.optional(),
    from_message_id: coreId.optional(),
    temporary: z.boolean().optional()
  })
  .strict()

const revision = z.number().int().nonnegative()

export const updateConversationSchema = z
  .object({
    command_id: commandId,
    id: coreId,
    expected_rev: revision,
    title: z.string().trim().min(1).max(200).optional(),
    generate_title: z.literal(true).optional(),
    archived: z.boolean().optional(),
    temporary: z.literal(false).optional()
  })
  .strict()
  .refine((v) => !v.generate_title || (v.title === undefined && v.archived === undefined && v.temporary === undefined),
    { message: 'Generate title must be a separate action' })

export const conversationRevisionSchema = z.object({ command_id: commandId, id: coreId, expected_rev: revision }).strict()
export const deleteConversationSchema = conversationRevisionSchema.extend({ temporary_only: z.literal(true).optional() })

export const markReadSchema = z.object({ id: coreId, through_message_id: coreId }).strict()

export const searchSchema = z
  .object({
    // Odin sets no query limit. The frame limit is the only bound, and the broker refuses a larger request by name.
    query: z.string().trim().min(1),
    conversation_id: coreId.optional(),
    limit: z.number().int().min(1).max(50).optional(),
    cursor: z.string().max(64).optional()
  })
  .strict()

export const messagesAroundSchema = z
  .object({
    conversation_id: coreId,
    message_id: coreId,
    before: z.number().int().min(0).max(50).optional(),
    after: z.number().int().min(0).max(50).optional()
  })
  .strict()

export const listMessagesSchema = z
  .object({ conversation_id: coreId, before: coreId.optional(), limit: z.number().int().min(1).max(100).optional() })
  .strict()

export const snapshotConversationSchema = z
  .object({ conversation_id: coreId, limit: z.number().int().min(1).max(100).optional() })
  .strict()

// 32,000 characters matches Odin's existing chat API limit.
export const submitSchema = z
  .object({
    client_submission_id: z.uuid(),
    conversation_id: coreId,
    text: z.string().max(32_000),
    attachments: z
      .array(z.object({ ref: coreId, add_to_knowledge: z.boolean(), voice_note: z.boolean().optional() }).strict())
      // The core's attachments_per_turn applies; this bound only keeps one submission inside a frame.
      .max(1000)
      .optional()
  })
  .strict()
  // As on Discord, a message may be only attachments.
  .refine((v) => v.text.trim().length > 0 || (v.attachments?.length ?? 0) > 0, { message: 'a message needs text or attachments' })

export const usageSchema = z.object({ period: z.enum(['24h', '7d', '30d', 'all']) }).strict()

export const reloadSchema = z.object({ scope: z.enum(['skills', 'config', 'context']) }).strict()

export const draftGetSchema = z.object({ conversation_id: coreId }).strict()

export const draftSetSchema = z.object({ conversation_id: coreId, text: z.string().max(32_000) }).strict()

// No count of its own: the renderer applies the core's announced per-turn limit to every way of attaching.
export const attachPathsSchema = z.object({ paths: z.array(z.string().min(1).max(4_096)).min(1) }).strict()

export const attachBytesSchema = z
  .object({
    name: z.string().min(1).max(255),
    mime: z.string().min(1).max(127),
    data: z.custom<Uint8Array>((value) => value instanceof Uint8Array, 'expected bytes')
  })
  .strict()

export const uploadAttachmentSchema = z.object({ id: z.uuid(), conversation_id: coreId }).strict()

export const cancelAttachmentSchema = z.object({ id: z.uuid() }).strict()

export const sideChatSchema = z.object({
  conversation_id: coreId,
  action: z.enum(['list', 'ask', 'stop', 'dismiss']),
  id: coreId.optional(), revision: z.number().int().positive().optional(),
  text: z.string().trim().min(1).max(16000).optional()
}).strict().refine(v => (v.action === 'ask') === (v.text !== undefined) &&
  (v.id === undefined) === (v.revision === undefined) &&
  (v.action === 'ask' || (v.action === 'list') === (v.id === undefined)))

const workKind = z.enum(['agent', 'task', 'loop', 'process', 'schedule', 'workflow'])

export const workListSchema = z.object({ kind: workKind.optional(), conversation_id: coreId.optional(),
  agent_id: coreId.optional(), previews: z.boolean().optional() }).strict()
  .refine(v => !v.agent_id || (v.kind === 'agent' && !!v.conversation_id), { message: 'Select an agent in its parent chat' })

export const workControlSchema = z
  .object({
    control_command_id: z.uuid(),
    kind: workKind,
    id: coreId,
    action: z.enum(['stop', 'cancel', 'restart', 'pause', 'resume', 'run_now', 'steer', 'dismiss']),
    manager_generation: z.string().min(1).max(512).optional(),
    run_id: coreId.optional(),
    generation: z.number().int().nonnegative().optional(),
    conversation_id: coreId.optional(),
    revision: z.number().int().nonnegative().optional(),
    from_panel: z.literal(true).optional(),
    text: z.string().min(1).optional()
  })
  .strict()
  .refine((v) => v.action !== 'steer' || (v.kind === 'agent' && Boolean(v.text)), { message: 'agent steering needs text' })
  .refine((v) => !v.from_panel || v.action === 'steer', { message: 'Only agent steers have a sender' })
  .refine((v) => v.text === undefined || v.action === 'steer', { message: 'text is only for agent steering' })

export const toolDetailSchema = z.object({ request_id: coreId, invocation_id: coreId }).strict()

export const toolOutputSchema = z
  .object({ cursor: z.string().min(1).max(512), limit: z.number().int().min(1).max(65_536) })
  .strict()

export const checkArtifactSchema = z.object({ ref: coreId }).strict()
export const fetchArtifactSchema = checkArtifactSchema.extend({ preview: z.literal('audio').optional() })

export const artifactActionSchema = z.object({ ref: coreId, name: z.string().min(1).max(255) }).strict()

export const reportPageSchema = z.object({ report_id: coreId, page: z.number().int().min(1).max(100_000) }).strict()

export const copyTextSchema = z.object({ text: z.string().max(2_000_000) }).strict()

export const controlSchema = z
  .object({
    control_command_id: z.uuid(),
    conversation_id: coreId,
    request_id: coreId,
    generation: z.number().int().positive()
  })
  .strict()

// 4,000 characters per steer item is Odin's existing steering limit.
// Acknowledgement only dismisses a bound outcome warning; it does not replay or undo work.
export const effectsAcknowledgeSchema = controlSchema
export const steerSchema = controlSchema.extend({ text: z.string().min(1).max(4_000) }).strict()

export const setAutostartSchema = z.object({ enabled: z.boolean() }).strict()
export const setAppearanceSchema = z.object({ appearance: z.enum(['system', 'dark', 'light']) }).strict()

const displayPictureTarget = z.discriminatedUnion('target', [
  z.object({ target: z.literal('user') }).strict(),
  z.object({ target: z.literal('personality'), key: z.string().min(1).max(100) }).strict()
])
export const displayNameSchema = z.object({ name: z.string().max(200) }).strict()
// 512 KB of PNG is at most 699,052 base64 characters.
export const displayPictureSchema = z.object({ target: displayPictureTarget, png_base64: z.string().min(1).max(699_052) }).strict()
export const displayPictureTargetSchema = z.object({ target: displayPictureTarget }).strict()

// An opaque notice token, not a path, journal record supplied by the window, or a core operation.
export const acknowledgeCleanupSchema = z.object({ id: z.string().min(1).max(128).refine((id) => id.trim().length > 0) }).strict()

const clock = z.string().regex(/^([01]\d|2[0-3]):[0-5]\d$/)

export const setNotificationsSchema = z
  .object({
    enabled: z.boolean().optional(),
    previews: z.boolean().optional(),
    quietHours: z.object({ enabled: z.boolean().optional(), start: clock.optional(), end: clock.optional() }).strict().optional()
  })
  .strict()

export const setMutedSchema = z.object({ conversation_id: coreId, muted: z.boolean() }).strict()

const settingsPath = z.string().min(1).max(200).regex(/^[A-Za-z0-9_]+(\.[A-Za-z0-9_-]+)*$/)
/** Any JSON value a settings leaf can hold, bounded so one change can't flood the core. */
const leafValue = z.json().refine((v) => JSON.stringify(v).length <= 64 * 1024, 'value too large')

export const settingsSetSchema = z
  .object({
    // Odin's revision is a hash of the whole configuration, so any change elsewhere changes it.
    expected_revision: z.string().min(1).max(128),
    changes: z
      .array(
        z.union([
          z.object({ path: settingsPath, value: leafValue }).strict(),
          z.object({ path: settingsPath, delete: z.literal(true) }).strict()
        ])
      )
      .min(1)
      .max(200)
  })
  .strict()

export const secretSetSchema = z.object({ path: settingsPath, value: z.string().min(1).max(16_384) }).strict()
export const secretClearSchema = z.object({ path: settingsPath }).strict()
export const secretUnlockSchema = z.object({}).strict()

/** The dedicated desktop methods a field may name as its apply handler. Nothing else passes. */
export const imageIntentSchema = z
  .object({
    expected_revision: z.string().min(1).max(128),
    operations: z
      .object({ image_model: z.enum(['follow', 'pin']).optional(), outer_model: z.enum(['follow', 'pin']).optional() })
      .strict()
      .refine((ops) => Object.keys(ops).length > 0, 'name image_model and/or outer_model')
  })
  .strict()

export const LEAF_EDITORS = ['models.main.set', 'models.agents.set'] as const
export const editLeafSchema = z
  .object({ method: z.enum(LEAF_EDITORS), params: z.record(z.string().regex(/^[A-Za-z0-9_]+$/), leafValue) })
  .strict()
  .refine((v) => {
    const keys = Object.keys(v.params).filter((key) => key !== 'expected_revision')
    const allowed = v.method === 'models.main.set' ? ['model', 'reasoning_effort'] : ['model', 'thinking_mode', 'auto_model_allowlist', 'model_selection_hints']
    return keys.length > 0 && keys.every((key) => allowed.includes(key)) && (v.method !== 'models.main.set' || typeof v.params.model === 'string')
  }, 'unsupported model settings')
  .refine((v) => v.params.expected_revision === undefined ||
    (typeof v.params.expected_revision === 'string' && v.params.expected_revision.length > 0 && v.params.expected_revision.length <= 128),
  'invalid settings revision')

const accountIndex = z.number().int().min(0).max(63)
export const codexIndexSchema = z.object({ index: accountIndex }).strict()
export const codexLabelSchema = z.object({ index: accountIndex, label: z.string().max(80) }).strict()
export const codexPollSchema = z.object({ login_id: z.uuid() }).strict()

export type ParseResult<T> = { ok: true; value: T } | { ok: false; error: CoreError }

export function parseRequest<T>(schema: z.ZodType<T>, raw: unknown): ParseResult<T> {
  const parsed = schema.safeParse(raw)
  if (parsed.success) return { ok: true, value: parsed.data }
  const first = parsed.error.issues[0]
  const where = first?.path.length ? ` at ${first.path.join('.')}` : ''
  return {
    ok: false,
    error: { code: 'bad_request', message: `invalid request${where}: ${first?.message ?? 'malformed'}`, disposition: 'rejected' }
  }
}

// ---- Management methods: one schema each (shared/api.ts, MANAGEMENT) -----------------------------------------------
// Bounds follow Odin's own: skill names up to 100 characters and code up to 50,000 (web/api_common.py), MCP server
// names as Odin's manager accepts them (tools/mcp/manager.py).

const empty = z.object({}).strict()
const toolName = z.string().min(1).max(128)
const skillName = z.string().min(1).max(100)
const skillCode = z.string().min(1).max(50_000)
const mcpName = z.string().min(1).max(128).regex(/^[A-Za-z_][A-Za-z0-9_]*$/)
const mcpRevision = { expected_revision: z.string().min(1).max(128).optional() }
const text = z.string().max(16_384)
const secretMap = z.record(z.string().min(1).max(256), text)
const hostAlias = z.string().min(1).max(64)
// Odin's rules for a new host (tools/hosts/control.py): existing aliases are only looked up, so they stay plain text.
const newHostAlias = z.string().regex(/^[A-Za-z][A-Za-z0-9_.-]{0,63}$/)
const sshUser = /^[A-Za-z_][A-Za-z0-9_.-]{0,63}$/
// Python's Unicode \w includes letters and numbers. Core normalizes DOMAIN\user for SSH.
const windowsUser = /^(?=.{1,64}$)(?:[\p{L}\p{N}_][\p{L}\p{N}_.-]*[\\/])?[\p{L}\p{N}_](?:[\p{L}\p{N}_. -]*[\p{L}\p{N}_])?$/u
const fingerprint = z.string().regex(/^SHA256:[A-Za-z0-9+/]{20,64}$/)
const scheduleId = z.string().min(1).max(64)
const memoryScope = z.string().min(1).max(128)
const memoryKey = z.string().min(1).max(256)
// Older cores list only the wire name. Newer ones include the logical identity
// as well. Alias suffixes can take a valid name past the former 200-char cap.
const listTarget = z.union([
  z.object({ name: z.string().min(1) }).strict(),
  z.object({ name: z.string().min(1), list_name: z.string().min(1), scope: z.enum(['personal', 'shared']) }).strict()
])
// Existing source labels are exact store identities. Only new ingestion trims and caps them.
const knowledgeSource = z.string().refine((value) => value.trim().length > 0, 'source is required')
const scheduleFields = {
  description: z.string().min(1).max(500).optional(),
  channel_id: z.string().max(128).optional(),
  cron: z.string().min(1).max(256).optional(),
  run_at: z.string().min(1).max(64).optional(),
  cron_timezone: z.string().min(1).max(64).optional(),
  trigger: scheduleTriggerSchema.optional(),
  message: z.string().max(4000).optional(),
  tool_name: z.string().min(1).max(128).optional(),
  tool_input: z.record(z.string(), z.json()).optional(),
  report_format: z.string().max(64).optional(),
  steps: z.array(z.json()).min(1).max(100).optional(),
  webhook_config: z.record(z.string(), z.json()).optional(),
  max_retries: z.number().int().min(0).max(100).optional(),
  retry_backoff_seconds: z.number().int().min(0).max(86_400).optional()
}

export const MANAGEMENT_SCHEMAS: Record<ManagementMethod, z.ZodType> = {
  outboundWebhooksList: empty,
  outboundWebhooksSave: z.object({
    expected_revision: z.string().min(1).max(128), id: coreId.optional(),
    name: z.string().max(128).optional(), url: z.string().min(1).max(2048).optional(),
    secret: z.string().max(256).optional(),
    events: z.array(z.enum(['all', 'tool_execution', 'alert', 'schedule', 'agent', 'loop', 'health', 'web_action', 'custom'])).max(8).optional(),
    enabled: z.boolean().optional(), scrub_secrets: z.boolean().optional(), verify_ssl: z.boolean().optional()
  }).strict().refine((v) => Boolean(v.id) || Boolean(v.url), 'New target requires URL')
    .refine((v) => Boolean(v.id) || (v.name?.length ?? 0) <= 100, 'New name exceeds 100 characters')
    .refine((v) => !v.events?.includes('all') || v.events.length === 1, 'All must be selected alone'),
  outboundWebhooksDelete: z.object({ id: coreId, expected_revision: z.string().min(1).max(128) }).strict(),
  outboundWebhooksTest: z.object({ id: coreId, expected_revision: z.string().min(1).max(128) }).strict(),
  emailLoginTest: z.object({
    protocol: z.enum(['imap', 'smtp']), password: secretSetSchema.shape.value.optional(),
    expected_revision: settingsSetSchema.shape.expected_revision
  }).strict(),
  auditDiffs: z.object({ tool: z.string().optional(), user: z.string().optional(), date: z.string().optional(), limit: z.union([z.number(), z.string()]).optional() }).strict(),
  auditFailures: z.object({ window: z.union([z.number(), z.string()]).optional() }).strict(),
  auditTail: z.object({ cursor: z.string().optional(), lines: z.number().int().optional() }).strict(),
  logsStats: empty,
  logsTail: z.object({ cursor: z.string().optional(), lines: z.number().int().optional() }).strict(),
  knowledgeChunks: z.object({ source: z.string().min(1) }).strict(),
  knowledgeDuplicates: z.object({ threshold: z.union([z.number(), z.string()]).optional() }).strict(),
  knowledgeMerge: z.object({ keep_source: knowledgeSource, remove_source: knowledgeSource }).strict(),
  knowledgeVersion: z.object({ source: z.string().min(1), version: z.number().int().min(0) }).strict(),
  knowledgeDiff: z.object({ source: z.string().min(1), v1: z.number().int().min(0), v2: z.number().int().min(0) }).strict(),
  learnedList: empty,
  learnedUpdate: z.object({ key: z.string(), user_id: z.string().nullable().optional(), content: z.string().optional(), category: z.string().optional() }).strict(),
  learnedDelete: z.object({ key: z.string(), user_id: z.string().nullable().optional() }).strict(),
  observabilityStats: empty,
  observabilityRisk: empty,
  observabilityFreshness: empty,
  observabilityBulkheads: empty,
  observabilityCompression: empty,
  recoveryStats: empty,
  recoveryRecent: z.object({ limit: z.union([z.number(), z.string()]).optional() }).strict(),
  capacitySnapshot: empty,
  poolsSsh: empty,
  poolsHttp: empty,
  poolsClose: z.object({ host: z.string().optional(), ssh_user: z.string().optional() }).strict(),
  openrouterCatalogue: empty,
  modelsStatus: empty,
  openrouterEndpoints: z.object({ model: z.string() }).strict(),
  openrouterSelect: z.object({ model: z.string(), provider_tag: z.string().optional(), expected_revision: z.string().optional() }).strict(),
  providersCompatDiagnostic: empty,
  trajectoriesList: empty,
  trajectoriesRead: z.object({ filename: z.string(), limit: z.union([z.number(), z.string()]).optional(), channel_id: z.string().optional(), user_id: z.string().optional(), tool_name: z.string().optional(), errors_only: z.union([z.boolean(), z.string()]).optional() }).strict(),
  trajectoriesSearch: z.object({ limit: z.union([z.number(), z.string()]).optional(), channel_id: z.string().optional(), user_id: z.string().optional(), tool_name: z.string().optional(), errors_only: z.union([z.boolean(), z.string()]).optional() }).strict(),
  trajectoriesMessage: z.object({ message_id: z.string() }).strict(),
  codexRefresh: z.object({ index: z.union([z.number(), z.string()]) }).strict(),
  toolsList: empty,
  toolsSetEnabled: z.object({ name: toolName, enabled: z.boolean() }).strict(),
  toolsTimeoutsGet: empty,
  toolsTimeoutsSet: z
    .object({ default_timeout: z.number().int().positive().optional(), overrides: z.record(toolName, z.number().int().positive()).optional() })
    .strict(),
  skillsList: empty,
  skillsGet: z.object({ name: skillName }).strict(),
  skillsSave: z.object({ name: skillName, code: skillCode, create: z.boolean() }).strict(),
  skillsValidate: z.object({ code: skillCode }).strict(),
  skillsTest: z.object({ name: skillName }).strict(),
  skillsSetEnabled: z.object({ name: skillName, enabled: z.boolean() }).strict(),
  skillsDelete: z.object({ name: skillName }).strict(),
  skillsConfigGet: z.object({ name: skillName }).strict(),
  skillsConfigSet: z.object({ name: skillName, config: z.record(z.string().max(256), z.json()) }).strict(),
  mcpStatus: empty,
  mcpSave: z
    .object({
      name: mcpName,
      create: z.boolean().optional(),
      ...mcpRevision,
      transport: z.enum(['stdio', 'http']).optional(),
      command: text.optional(),
      args: z.array(text).max(256).optional(),
      url: text.optional(),
      cwd: text.optional(),
      timeout_seconds: z.number().positive().max(86_400).optional(),
      enabled: z.boolean().optional(),
      tool_allowlist: z.array(z.string().max(256)).max(4096).nullable().optional(),
      headers_set: secretMap.optional(),
      headers_remove: z.array(z.string().max(256)).max(256).optional(),
      env_set: secretMap.optional(),
      env_remove: z.array(z.string().max(256)).max(256).optional()
    })
    .strict(),
  mcpSetEnabled: z.object({ name: mcpName, enabled: z.boolean(), ...mcpRevision }).strict(),
  mcpDelete: z.object({ name: mcpName, ...mcpRevision }).strict(),
  mcpReconnect: z.object({ name: mcpName, ...mcpRevision }).strict(),
  mcpCancelStart: z.object({ name: mcpName, startup_id: z.string().min(1).max(128) }).strict(),
  mcpRefreshTools: z.object({ name: mcpName, ...mcpRevision }).strict(),
  mcpTools: z.object({ name: mcpName }).strict(),
  mcpSetGlobalEnabled: z.object({ enabled: z.boolean(), ...mcpRevision }).strict(),
  mcpSetLimits: z
    .object({
      ...mcpRevision,
      max_published_tools_per_server: z.number().int().min(0).max(1_000_000).optional(),
      max_published_tools_global: z.number().int().min(0).max(1_000_000).optional()
    })
    .strict(),
  hostsList: empty,
  hostsSettings: z.object({ default_host: z.string().max(64).optional(), allow_host_tofu: z.boolean().optional() }).strict(),
  hostsPublicKey: empty,
  hostsPrepare: z
    .object({
      alias: newHostAlias,
      address: z.string().min(1).max(253),
      ssh_user: z.string(),
      port: z.number().int().min(1).max(65_535).optional(),
      os: z.enum(['linux', 'macos', 'windows']).optional(),
      description: z.string().max(200).optional(),
      enabled: z.boolean().optional(),
      trust_mode: z.enum(['pinned', 'ca', 'tofu']),
      expected_fingerprints: z.array(fingerprint).max(16).optional(),
      candidate_fingerprints: z.array(fingerprint).max(16).optional(),
      confirm_tofu: z.boolean().optional(),
      confirm_local: z.boolean().optional()
    })
    .strict()
    .refine(({ os, ssh_user }) => sshUser.test(ssh_user) || (os === 'windows' && windowsUser.test(ssh_user)),
      { path: ['ssh_user'], message: 'Invalid SSH user' }),
  hostsTest: z.object({ token: z.uuid() }).strict(),
  hostsImportLegacy: z.object({ alias: hostAlias }).strict(),
  hostsCommit: z.object({ token: z.uuid() }).strict(),
  hostsSetEnabled: z.object({ alias: hostAlias, enabled: z.boolean() }).strict(),
  hostsReferences: z.object({ alias: hostAlias }).strict(),
  hostsDelete: z.object({ alias: hostAlias }).strict(),
  hostsForceRevoke: z.object({ alias: hostAlias }).strict(),
  schedulesList: empty,
  // A new schedule names its action; a change names the schedule, and its action stays what it was.
  schedulesSave: z.union([
    z.object({ ...scheduleFields, action: z.enum(['reminder', 'check', 'workflow', 'webhook', 'digest']).optional() }).strict(),
    z.object({ ...scheduleFields, id: scheduleId, paused: z.boolean().optional() }).strict()
  ]),
  schedulesDelete: z.object({ id: scheduleId }).strict(),
  schedulesRun: z.object({ id: scheduleId }).strict(),
  schedulesResetFailures: z.object({ id: scheduleId }).strict(),
  schedulesHistory: z.object({ id: scheduleId.optional(), limit: z.number().int().min(1).max(500).optional() }).strict(),
  schedulesValidateCron: z.object({ expression: z.string().min(1).max(256), timezone: z.string().min(1).max(64).optional() }).strict(),
  personalityGet: empty,
  personalitySet: z
    .object({
      preset: z.string().min(1).max(64),
      custom_name: z.string().max(200).optional(),
      custom_identity: z.string().max(20_000).optional(),
      custom_voice: z.string().max(20_000).optional()
    })
    .strict(),
  personalityPresetsSave: z
    .object({
      name: z.string().min(1).max(64),
      display_name: z.string().max(200).optional(),
      identity: z.string().max(20_000).optional(),
      voice: z.string().max(20_000).optional()
    })
    .strict(),
  personalityPresetsDelete: z.object({ name: z.string().min(1).max(64) }).strict(),
  memoryList: empty,
  memoryGet: z.object({ scope: memoryScope, key: memoryKey.optional() }).strict(),
  memorySet: z.object({ scope: memoryScope, key: memoryKey, value: z.json() }).strict(),
  memoryDelete: z.object({ scope: memoryScope, key: memoryKey }).strict(),
  memoryBulkDelete: z.object({ entries: z.array(z.object({ scope: memoryScope, key: memoryKey }).strict()).min(1).max(1000) }).strict(),
  listsList: empty,
  listsGet: listTarget,
  listsDelete: listTarget,
  knowledgeList: empty,
  knowledgeSearch: z.object({ q: z.string().trim().min(1), limit: z.number().int().min(1).max(100).optional() }).strict(),
  knowledgeIngest: z.object({ source: z.string().trim().min(1).max(100), content: z.string().trim().min(1).max(500_000) }).strict(),
  knowledgeReingest: z.object({ source: knowledgeSource }).strict(),
  knowledgeDelete: z.object({ source: knowledgeSource }).strict(),
  knowledgeVersions: z.object({ source: knowledgeSource }).strict(),
  knowledgeRestore: z.object({ source: knowledgeSource, version: z.number().int().min(0) }).strict(),
  auditQuery: z
    .object({
      tool: z.string().max(128).optional(),
      user: z.string().max(128).optional(),
      host: z.string().max(128).optional(),
      q: z.string().max(1000).optional(),
      date: z.string().max(32).optional(),
      error_only: z.boolean().optional(),
      limit: z.number().int().min(1).max(1000).optional()
    })
    .strict(),
  auditVerify: empty,
  healthGet: empty,
  logsSearch: z
    .object({
      q: z.string().max(1000).optional(),
      level: z.enum(['error', 'info', 'all']).optional(),
      tool: z.string().max(128).optional(),
      start: z.string().max(64).optional(),
      end: z.string().max(64).optional(),
      limit: z.number().int().min(1).max(1000).optional()
    })
    .strict(),
  turnStateList: z.object({ limit: z.number().int().min(1).max(500).optional() }).strict(),
  computerStatus: empty,
  computerReconcile: z.object({ session_id: z.string().min(1).max(128), generation: z.number().int().min(0), acknowledgment: z.string().max(300).optional() }).strict()
}

