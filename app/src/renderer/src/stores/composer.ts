// The composer's per-conversation state: the saved draft and the attachments waiting to be sent.
// Attachments upload as soon as they are added, so sending is quick; nothing is sent while one is still uploading or
// has failed, and the user always decides whether an attachment goes into knowledge.
import { reactive } from 'vue'
import { odin } from '../bridge'
import type { AttachmentProgress, Result, StagedAttachment, StagedBatch } from '../../../shared/api'

export interface ComposerAttachment {
  id: string
  name: string
  size: number
  mime: string
  /** A blob: URL for an image or recording the window already holds. */
  previewUrl?: string
  status: 'staged' | 'uploading' | 'ready' | 'failed'
  sent: number
  ref?: string
  error?: string
  addToKnowledge: boolean
  /** A recording from the record button: its speech is the message. */
  voiceNote?: boolean
  /** The same blob the player uses, for re-staging a recording after a definite failure. */
  take?: Blob
  retryable?: boolean
  /** The voice note's length, in whole seconds. */
  seconds?: number
  /** Sent with a submission whose answer hasn't come back: kept, and not sent again, until it settles. */
  held?: string
}

/** How many attachments one message may carry, as the core announces it; null until known. */
let perTurn: number | null = null

async function perTurnLimit(): Promise<number | null> {
  if (perTurn !== null) return perTurn
  let status: Awaited<ReturnType<typeof odin.status>>
  try {
    status = await odin.status()
  } catch {
    return null // unknown for now: the core still refuses a message with too many
  }
  const announced = status.ok ? status.result.limits?.attachments_per_turn : undefined
  if (typeof announced === 'number' && announced > 0) perTurn = announced
  return perTurn
}

/** Places granted to attachments still on their way into the composer, by conversation. */
const reserved = new Map<string, number>()

function release(conversationId: string): void {
  const left = (reserved.get(conversationId) ?? 0) - 1
  if (left > 0) reserved.set(conversationId, left)
  else reserved.delete(conversationId)
}

/**
 * Keeps a batch within the core's per-turn limit, saying honestly what didn't fit. The places it grants are reserved
 * at once, so batches added at the same time can't share one; each is released as its attachment arrives or fails.
 */
async function fitting<T>(conversationId: string, items: readonly T[]): Promise<readonly T[]> {
  const limit = await perTurnLimit()
  const used = attachmentsFor(conversationId).length + (reserved.get(conversationId) ?? 0)
  const room = limit === null ? items.length : Math.max(0, limit - used)
  const kept = items.slice(0, room)
  reserved.set(conversationId, (reserved.get(conversationId) ?? 0) + kept.length)
  if (limit !== null && items.length > room) {
    composer.errors = [
      ...composer.errors,
      `Odin takes up to ${limit} attachment${limit === 1 ? '' : 's'} per message; ${items.length - room} weren't added.`
    ]
  }
  return kept
}

/** Conversations deleted for good: nothing is staged, drafted or loaded for them again. */
const gone = new Set<string>()

export const composer = reactive({
  staging: {} as Record<string, number | undefined>,
  attachments: {} as Record<string, ComposerAttachment[] | undefined>,
  drafts: {} as Record<string, string | undefined>,
  /** Conversations with a send from the box still out, whichever Composer started it. */
  sending: {} as Record<string, true | undefined>,
  /** Why the last files couldn't be attached, until the next attempt. */
  errors: [] as string[]
})

let listening = false

function listen(): void {
  if (listening) return
  listening = true
  odin.onAttachmentProgress((progress: AttachmentProgress) => {
    for (const list of Object.values(composer.attachments)) {
      const item = list?.find((a) => a.id === progress.id)
      if (item) item.sent = progress.sent
    }
  })
}

export function attachmentsFor(conversationId: string | null): ComposerAttachment[] {
  return conversationId ? (composer.attachments[conversationId] ?? []) : []
}

export async function loadDraft(conversationId: string): Promise<string> {
  const known = composer.drafts[conversationId]
  if (known !== undefined) return known
  const loaded = await odin.getDraft(conversationId)
  const text = loaded.ok ? loaded.result.text : ''
  if (gone.has(conversationId)) return '' // deleted while it loaded: nothing comes back
  composer.drafts[conversationId] ??= text
  return composer.drafts[conversationId] ?? ''
}

const saveTimers = new Map<string, ReturnType<typeof setTimeout>>()
/** Each draft's revision. Every change moves it on, so what finishes late clears a draft only if nothing touched it since. */
const revisions = new Map<string, number>()

export function draftRevision(conversationId: string): number {
  return revisions.get(conversationId) ?? 0
}

/** Keeps the draft in memory now and in the profile shortly after typing stops. */
export function saveDraft(conversationId: string, text: string, immediate = false): void {
  if (gone.has(conversationId)) return
  revisions.set(conversationId, draftRevision(conversationId) + 1)
  composer.drafts[conversationId] = text
  const pending = saveTimers.get(conversationId)
  if (pending) clearTimeout(pending)
  // Main already debounces disk writes and flushes on Quit. It cannot flush a
  // last Home edit, a handoff or a clear still waiting on a renderer timer.
  if (conversationId === HOME_DRAFT || immediate || !text) {
    saveTimers.delete(conversationId)
    void odin.setDraft(conversationId, text)
    return
  }
  saveTimers.set(
    conversationId,
    setTimeout(() => {
      saveTimers.delete(conversationId)
      void odin.setDraft(conversationId, text)
    }, 300)
  )
}

/** One profile draft for Home. Attachments still need a real chat before upload. */
export const HOME_DRAFT = 'local:home:new'
function isHomeKey(id: string): boolean { return id === HOME_DRAFT }

/** Include the picker and byte-staging delay, before anything is visible in the tray. */
export async function stageForBox(id: string, operation: () => Promise<void>): Promise<void> {
  composer.staging[id] = (composer.staging[id] ?? 0) + 1
  try { await operation() }
  catch { composer.errors = ['Could not add that attachment.'] }
  finally {
    const remaining = (composer.staging[id] ?? 1) - 1
    if (remaining) composer.staging[id] = remaining
    else delete composer.staging[id]
  }
}

/** Move, never clone, a draft to its newly confirmed chat. Preserve the staged file handles. */
export function adoptHomeDraft(key: string, id: string): boolean {
  if (!isHomeKey(key) || !id || isHomeKey(id) || gone.has(id) || composer.staging[key] ||
      composer.drafts[id] || attachmentsFor(id).length || box.owner !== key) return false
  saveDraft(id, box.text, true)
  saveDraft(key, '')
  composer.attachments[id] = attachmentsFor(key)
  delete composer.attachments[key]
  return true
}

export async function uploadStaged(id: string): Promise<void> {
  if (isHomeKey(id) || gone.has(id)) return
  await Promise.all(attachmentsFor(id).filter(a => a.status === 'staged').map(a => {
    a.status = 'uploading'
    return upload(id, a.id)
  }))
}

/** Files dropped on the composer or chosen in the system picker. */
export async function addFiles(conversationId: string, files: readonly File[]): Promise<void> {
  listen()
  await addBatch(conversationId, await odin.attachFiles(files), files)
}

export async function pickFiles(conversationId: string): Promise<void> {
  listen()
  await addBatch(conversationId, await odin.pickFiles(), [])
}

/** Clipboard images have no file on disk, so their bytes are attached directly; pasted files keep their path. */
export async function addPasted(conversationId: string, files: readonly File[]): Promise<void> {
  listen()
  const images = files.filter((f) => f.type.startsWith('image/'))
  const others = files.filter((f) => !f.type.startsWith('image/'))
  if (others.length) await addFiles(conversationId, others)
  const kept = await fitting(conversationId, images)
  let settled = 0
  try {
    for (const image of kept) {
      const name = image.name || `pasted-image.${image.type.split('/')[1] ?? 'png'}`
      try {
        const staged = await odin.attachBytes({ name, mime: image.type, data: new Uint8Array(await image.arrayBuffer()) })
        if (staged.ok) start(conversationId, staged.result, URL.createObjectURL(image))
        else composer.errors = [...composer.errors, staged.error.message]
      } catch {
        // One image that can't be read or staged doesn't stop the rest.
        composer.errors = [...composer.errors, `Couldn't attach ${name}.`]
      } finally {
        settled += 1
        release(conversationId)
      }
    }
  } finally {
    // Whatever stops the batch, every place it reserved is given back.
    for (; settled < kept.length; settled += 1) release(conversationId)
  }
}

async function addBatch(conversationId: string, batch: Result<StagedBatch>, files: readonly File[]): Promise<void> {
  if (!batch.ok) {
    composer.errors = [batch.error.message]
    return
  }
  composer.errors = batch.result.errors
  const kept = await fitting(conversationId, batch.result.staged)
  for (const staged of batch.result.staged) if (!kept.includes(staged)) void odin.cancelAttachment(staged.id)
  for (const staged of kept) {
    const source = files.find((f) => f.name === staged.name && f.size === staged.size)
    const preview = source && source.type.startsWith('image/') ? URL.createObjectURL(source) : undefined
    start(conversationId, staged, preview)
    release(conversationId)
  }
}

/**
 * A conversation was deleted for good: its tray goes, with the window's copies of its files (each preview is revoked)
 * and what the main process still holds for them, and nothing staged for it later lands there. Switching, hiding and a
 * list that omits it for a while are not deletions.
 */
export function forgetConversation(conversationId: string): void {
  gone.add(conversationId)
  for (const item of composer.attachments[conversationId] ?? []) removeAttachment(conversationId, item.id)
  delete composer.attachments[conversationId]
  delete composer.drafts[conversationId]
  // A draft save still waiting goes too, and the saved draft is cleared (the main process also forgets it on the
  // deletion, and refuses any later write for it).
  const pending = saveTimers.get(conversationId)
  if (pending) clearTimeout(pending)
  saveTimers.delete(conversationId)
  try {
    void odin.setDraft(conversationId, '').catch(() => undefined)
  } catch {
    // The main process forgets the saved draft on the deletion as well.
  }
  reserved.delete(conversationId)
  // What its unanswered sends held went with the tray.
  for (const [submissionId, record] of held) if (record.conversationId === conversationId) held.delete(submissionId)
}

function start(conversationId: string, staged: StagedAttachment, previewUrl?: string,
  voice?: { seconds: number; take: Blob; error?: string }): void {
  if (gone.has(conversationId)) {
    // Staged after its conversation was deleted: dropped, not shown.
    void odin.cancelAttachment(staged.id)
    if (previewUrl) URL.revokeObjectURL(previewUrl)
    return
  }
  // Push through the reactive object, so the composer sees the new attachment.
  if (!composer.attachments[conversationId]) composer.attachments[conversationId] = []
  composer.attachments[conversationId]!.push({
    ...staged, previewUrl, status: voice?.error ? 'failed' : isHomeKey(conversationId) ? 'staged' : 'uploading', sent: 0, addToKnowledge: false,
    ...(voice ? { voiceNote: true, seconds: voice.seconds, take: voice.take } : {}),
    ...(voice?.error ? { error: voice.error, retryable: true } : {})
  })
  if (!voice?.error && !isHomeKey(conversationId)) void upload(conversationId, staged.id)
}

function stamp(at: Date): string {
  const two = (n: number): string => String(n).padStart(2, '0')
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())} ${two(at.getHours())}.${two(at.getMinutes())}.${two(at.getSeconds())}`
}

/**
 * Holds a place in a conversation's tray for a recording about to start, so the finished take always fits. Returns
 * null once the place is held, or why it can't be: the message already carries all the attachments Odin takes.
 */
export async function holdPlace(conversationId: string): Promise<string | null> {
  const limit = await perTurnLimit()
  const used = attachmentsFor(conversationId).length + (reserved.get(conversationId) ?? 0)
  if (limit !== null && used >= limit) {
    return `This message already has ${limit} attachment${limit === 1 ? '' : 's'}, the most Odin takes. Remove one to record a voice note.`
  }
  reserved.set(conversationId, (reserved.get(conversationId) ?? 0) + 1)
  return null
}

/** Gives back a place holdPlace held, for a recording that ended without a note. */
export function releasePlace(conversationId: string): void {
  release(conversationId)
}

/**
 * A finished recording, attached to its conversation as a voice note in the place held for it when it started (which
 * is given back here, whatever happens). It plays from the window's own copy.
 */
export async function addVoiceNote(conversationId: string, take: Blob, seconds: number): Promise<void> {
  listen()
  const name = `Voice note ${stamp(new Date())}.webm`
  try {
    const staged = await stageVoice(name, take)
    // Even a local staging refusal must leave the only copy playable. A local ID owns its tray slot, not an upload.
    const metadata = staged.ok ? staged.result : { id: crypto.randomUUID(), name, mime: 'audio/webm', size: take.size }
    start(conversationId, metadata, URL.createObjectURL(take), { seconds, take, error: staged.ok ? undefined : staged.error.message })
  } finally {
    release(conversationId)
  }
}

async function stageVoice(name: string, take: Blob): Promise<Result<StagedAttachment>> {
  try {
    return await odin.attachBytes({ name, mime: 'audio/webm', data: new Uint8Array(await take.arrayBuffer()) })
  } catch {
    return { ok: false, error: { code: 'internal', message: "Couldn't attach the voice note." } }
  }
}

/** Retry in place: no second slot, no second player URL, and no implicit send. */
export async function retryVoiceNote(conversationId: string, id: string): Promise<void> {
  const item = attachmentsFor(conversationId).find((a) => a.id === id)
  if (!item?.take || item.status !== 'failed' || !item.retryable || item.held) return
  item.status = 'uploading'
  item.sent = 0
  delete item.error
  const staged = await stageVoice(item.name, item.take)
  if (!attachmentsFor(conversationId).includes(item)) {
    if (staged.ok) void odin.cancelAttachment(staged.result.id)
    return
  }
  if (!staged.ok) {
    item.status = 'failed'
    item.error = staged.error.message
    return
  }
  item.id = staged.result.id
  delete item.retryable
  if (isHomeKey(conversationId)) { item.status = 'staged'; return }
  await upload(conversationId, item.id)
}

async function upload(conversationId: string, id: string): Promise<void> {
  let result: Awaited<ReturnType<typeof odin.uploadAttachment>>
  try {
    result = await odin.uploadAttachment({ id, conversation_id: conversationId })
  } catch {
    result = { ok: false, error: { code: 'internal', disposition: 'outcome_unknown', message: "Couldn't confirm the upload." } }
  }
  const item = composer.attachments[conversationId]?.find((a) => a.id === id)
  if (!item) return // removed while uploading
  if (result.ok) {
    item.status = 'ready'
    item.ref = result.result.ref
    item.sent = item.size
  } else if (result.error.code === 'cancelled') remove(conversationId, id)
  else {
    item.status = 'failed'
    item.error = result.error.message
    if (item.take) item.retryable = result.error.code !== 'no_receipt' && result.error.disposition !== 'outcome_unknown'
  }
}

export function setKnowledge(conversationId: string, id: string, value: boolean): void {
  const item = composer.attachments[conversationId]?.find((a) => a.id === id)
  if (item) item.addToKnowledge = value
}

/** Removes an attachment from the composer: stops its upload, and releases what the main process holds for it. */
export function removeAttachment(conversationId: string, id: string): void {
  void odin.cancelAttachment(id)
  remove(conversationId, id)
}

function remove(conversationId: string, id: string): void {
  const list = composer.attachments[conversationId]
  const item = list?.find((a) => a.id === id)
  if (item?.previewUrl) URL.revokeObjectURL(item.previewUrl)
  composer.attachments[conversationId] = list?.filter((a) => a.id !== id)
}

/** The attachments to send, or null while any is still uploading or has failed. */
export type OutgoingAttachment = { ref: string; add_to_knowledge: boolean; voice_note?: boolean }

export function readyAttachments(conversationId: string): OutgoingAttachment[] | null {
  const list = attachmentsFor(conversationId).filter((a) => !a.held)
  if (list.some((a) => a.status !== 'ready' || !a.ref)) return null
  return list.map((a) => ({ ref: a.ref as string, add_to_knowledge: a.addToKnowledge, ...(a.voiceNote ? { voice_note: true } : {}) }))
}

/**
 * What the composer box shows, and the conversation it belongs to: none while switching, so nothing is sent to the
 * wrong one. `pending` is the conversation whose draft is loading; what is typed meanwhile is that draft.
 */
export const box = reactive({ owner: null as string | null, pending: null as string | null, text: '' })

/** Shows a conversation's draft once it has loaded, unless the user has moved on by then. */
export async function showDraft(conversationId: string | null, stillCurrent: () => boolean): Promise<void> {
  box.owner = null
  box.pending = conversationId
  box.text = '' // the previous draft is already saved under its own conversation
  if (!conversationId) return
  // Typing during the load is saved as this draft, so the loaded text is whatever was typed, if anything was.
  const draft = await loadDraft(conversationId)
  if (!stillCurrent()) return
  box.pending = null
  box.text = draft
  box.owner = conversationId
}

/** The user typed: the text is the draft of the conversation the box belongs to, or is loading. */
export function edit(text: string): void {
  box.text = text
  const target = box.owner ?? box.pending
  if (target) saveDraft(target, text)
}

/** After a send or a command, clears the draft it came from, only if nothing touched it since; the box follows. */
/** Clears the draft if it is still at `revision`; says whether it did. */
export function clearSubmitted(conversationId: string, revision: number): boolean {
  if (draftRevision(conversationId) !== revision) return false
  saveDraft(conversationId, '')
  if (box.owner === conversationId) box.text = ''
  return true
}

/** Runs a slash command typed in the box. Once it has run, only the draft it came from is cleared, if untouched. */
export async function runBoxCommand<T>(run: () => Promise<T>): Promise<T> {
  const owner = box.owner ?? box.pending
  const revision = owner ? draftRevision(owner) : -1
  const submitted = box.text
  const outcome = await run()
  if (outcome === false) return outcome
  if (owner) clearSubmitted(owner, revision)
  else if (!box.owner && !box.pending && box.text === submitted) box.text = '' // no conversation, so nothing saved
  return outcome
}

/**
 * Sends the box's text and attachments to the conversation it belongs to, which must be the open one. Afterwards
 * only what was sent goes: the draft if it is still the text that was sent, and the attachments sent with it.
 */
/** A send from the box, from the moment it starts until its call returns. */
export interface SendAttempt {
  /** The submission it sent, bound by the store before dispatch. */
  submissionId: string | null
  /** Its reply didn't come back and its message wasn't committed meanwhile: the core may have admitted it. */
  unanswered: boolean
  claimed: boolean
}

/** The send out in each conversation: one at a time, shared by every Composer, so leaving and coming back can't start a second. */
const attempts = new Map<string, SendAttempt>()

export function isSending(conversationId: string | null): boolean {
  return Boolean(conversationId && composer.sending[conversationId])
}

/**
 * The store's send in `conversationId` takes the box's attempt there, if it is the box's own (the first to ask, in
 * the same turn sendBox starts it), to bind it to the submission before dispatch.
 */
export function claimSendAttempt(conversationId: string): SendAttempt | null {
  const attempt = attempts.get(conversationId)
  if (!attempt || attempt.claimed) return null
  attempt.claimed = true
  return attempt
}

export async function sendBox(
  openConversation: string | null,
  deliver: (text: string, attachments: OutgoingAttachment[]) => Promise<boolean>
): Promise<boolean> {
  const conversationId = box.owner
  if (!conversationId || conversationId !== openConversation) return false
  if (attempts.has(conversationId)) return false
  const refs = readyAttachments(conversationId)
  if (refs === null) return false
  const revision = draftRevision(conversationId)
  const text = box.text.trim()
  const sentIds = attachmentsFor(conversationId).filter((a) => !a.held).map((a) => a.id)
  const attempt: SendAttempt = { submissionId: null, unanswered: false, claimed: false }
  attempts.set(conversationId, attempt)
  composer.sending[conversationId] = true
  let accepted: boolean
  try {
    accepted = await deliver(text, refs)
  } finally {
    attempts.delete(conversationId)
    delete composer.sending[conversationId]
  }
  if (!accepted) return false
  if (gone.has(conversationId)) return true
  // Only a send that cleared the box may put its caption back; words typed or deleted meanwhile are the owner's.
  const cleared = clearSubmitted(conversationId, revision)
  if (attempt.unanswered && attempt.submissionId !== null && sentIds.length) {
    // Its answer hasn't come back (a lost reply): the attachments stay, held for that submission, until the core's
    // answer settles them. They go once it is accepted, and come back if it is refused.
    hold(conversationId, attempt.submissionId, sentIds, text, cleared ? draftRevision(conversationId) : null)
  } else {
    removeSent(conversationId, sentIds)
  }
  return true
}

/** Submissions sent without a known answer, and what they hold. `restore`: the cleared draft's revision, if the send cleared it. */
const held = new Map<string, { conversationId: string; ids: string[]; text: string; restore: number | null }>()

function hold(conversationId: string, submissionId: string, ids: string[], text: string, restore: number | null): void {
  for (const item of attachmentsFor(conversationId)) if (ids.includes(item.id)) item.held = submissionId
  held.set(submissionId, { conversationId, ids, text, restore })
}

/**
 * A held submission's answer arrived. Accepted, its attachments go, as after any send. Refused, they come back to the
 * tray, and so does its caption if the send cleared it and the draft is still that cleared one; nothing returns to a
 * deleted conversation.
 */
export function settleHeld(submissionId: string, accepted: boolean): void {
  const record = held.get(submissionId)
  if (!record) return
  held.delete(submissionId)
  const { conversationId, ids, text, restore } = record
  if (gone.has(conversationId)) return
  if (accepted) {
    removeSent(conversationId, ids.filter((id) => attachmentsFor(conversationId).some((a) => a.id === id && a.held === submissionId)))
    return
  }
  for (const item of attachmentsFor(conversationId)) if (item.held === submissionId) delete item.held
  if (text && restore !== null && draftRevision(conversationId) === restore) {
    saveDraft(conversationId, text)
    if (box.owner === conversationId && !box.text) box.text = text
  }
}

/** After a send, removes exactly the attachments that went with it; any added since stay. */
export function removeSent(conversationId: string, ids: readonly string[]): void {
  for (const id of ids) remove(conversationId, id)
}
