// A deleted conversation's drafts, and a resume word sent with attachments, through the window's own stores.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

type Store = typeof import('../../src/renderer/src/store')
type Composer = typeof import('../../src/renderer/src/stores/composer')

// The main process's saved drafts, as its store keeps them (test/drafts.test.ts covers the store itself).
let drafts: Map<string, string>
let submits: Array<{ client_submission_id: string; text: string }> = []
// What the next submit answers; null: accepted.
let answers: unknown[] = []
const lost = { ok: false, error: { code: 'no_receipt', message: 'No receipt', disposition: 'outcome_unknown' } }
let store: Store
let composer: Composer

const deleted = (id: string) => store.applyEvent({ type: 'conversation.deleted', seq: 10, at: '', cursor: '10',
  entity: { kind: 'conversation', id }, payload: { conversation_id: id } })

beforeEach(async () => {
  vi.resetModules()
  vi.useFakeTimers()
  submits = []
  answers = []
  drafts = new Map()
  vi.stubGlobal('window', { odin: {
    status: async () => ({ ok: true, result: { limits: { attachments_per_turn: 10 } } }),
    setDraft: async (id: string, text: string) => {
      if (text) drafts.set(id, text)
      else drafts.delete(id)
      return { ok: true, result: { saved: true } }
    },
    getDraft: async (id: string) => ({ ok: true, result: { text: drafts.get(id) ?? '' } }),
    onAttachmentProgress: () => () => undefined,
    cancelAttachment: async () => ({ ok: true, result: { cancelled: true } }),
    attachBytes: async (p: { name: string; mime: string; data: Uint8Array }) =>
      ({ ok: true, result: { id: 'a1', name: p.name, mime: p.mime, size: p.data.length } }),
    uploadAttachment: async () => ({ ok: true, result: { ref: 'f_a1' } }),
    submit: async (p: { client_submission_id: string; text: string }) => {
      submits.push(p)
      return answers.shift() ?? { ok: true, result: { disposition: 'accepted', request_id: 'r_new', message_id: 'm_new', generation: 1 } }
    }
  } })
  store = await import('../../src/renderer/src/store')
  composer = await import('../../src/renderer/src/stores/composer')
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function open(outcomes: Array<'suspended' | 'interrupted' | 'completed'>): void {
  store.state.activeId = 'c1'
  store.state.app.link = 'ready'
  store.state.views.c1 = { status: 'ready', hasData: true, epoch: store.state.recoveryEpoch, loadEpoch: store.state.recoveryEpoch,
    watermark: 0, loadToken: 0, running: null, queued: [], unresolved: [], tools: {}, controls: {}, messages: [], hasMore: false,
    recent: outcomes.map((outcome, i) => ({ request_id: `r${i}`, generation: 1, outcome, unknown_effects: 0, at: '' })) } as never
}

async function stageNote(): Promise<void> {
  await composer.showDraft('c1', () => true)
  await composer.holdPlace('c1')
  await composer.addVoiceNote('c1', new Blob(['synthetic']), 5)
  await vi.waitFor(() => expect(composer.attachmentsFor('c1')[0]?.status).toBe('ready'))
}

describe('a resume word with attachments', () => {
  for (const text of ['continue', 'Resume!', '  CONTINUE. ']) {
    it(`keeps the note in the tray when "${text.trim()}" would resume stopped work`, async () => {
      open(['completed', 'suspended'])
      await stageNote()
      composer.edit(text)
      const sent = await composer.sendBox('c1', (body, refs) => store.send(body, 'queue', refs))
      expect(sent).toBe(false)
      expect(submits).toEqual([])
      expect(composer.attachmentsFor('c1')).toHaveLength(1)
      expect(store.state.notice).toMatch(/can't take attachments\. Use Resume on that request/)
    })
  }

  it('is sent as a message when nothing is stopped, or with other words', async () => {
    open(['completed', 'interrupted'])
    await stageNote()
    composer.edit('continue please')
    expect(await composer.sendBox('c1', (body, refs) => store.send(body, 'queue', refs))).toBe(true)
    open(['completed'])
    await stageNote()
    composer.edit('continue')
    expect(await composer.sendBox('c1', (body, refs) => store.send(body, 'queue', refs))).toBe(true)
    expect(submits).toHaveLength(2)
    expect(store.isResumeCommand('continue please')).toBe(false)
    expect(store.isResumeCommand('resume...')).toBe(true)
  })
})

describe("a deleted conversation's draft", () => {
  for (const flushed of [true, false]) {
    it(`goes from the window and the profile (${flushed ? 'saved' : 'still waiting to save'})`, async () => {
      composer.saveDraft('c1', 'private test caption')
      composer.saveDraft('c2', 'unrelated')
      if (flushed) await vi.advanceTimersByTimeAsync(400)
      deleted('c1')
      await vi.advanceTimersByTimeAsync(400)
      expect(drafts.has('c1')).toBe(false)
      expect(drafts.get('c2')).toBe('unrelated')
      expect(composer.composer.drafts.c1).toBeUndefined()
      // Typing for it afterwards saves nothing.
      composer.saveDraft('c1', 'late')
      await vi.advanceTimersByTimeAsync(400)
      expect(drafts.has('c1')).toBe(false)
    })
  }

  it('is not loaded back by a load that finishes after the deletion', async () => {
    drafts.set('c1', 'synthetic caption')
    const loading = composer.showDraft('c1', () => false)
    deleted('c1')
    await loading
    expect(composer.composer.drafts.c1).toBeUndefined()
    expect(await composer.loadDraft('c1')).toBe('')
  })
})

function openWith(recent: Array<[string, number, 'suspended' | 'interrupted' | 'completed']>, running: [string, number] | null = null): void {
  open([])
  const view = store.state.views.c1 as unknown as { recent: unknown[]; running: unknown }
  view.recent = recent.map(([request_id, generation, outcome]) => ({ request_id, generation, outcome, unknown_effects: 0, at: '' }))
  view.running = running && { request_id: running[0], generation: running[1] }
}

const send = (): Promise<boolean> => composer.sendBox('c1', (body, refs) => store.send(body, 'queue', refs))
const refused = (id: string) => store.applyReceipt({ id, settled: { ok: false,
  error: { code: 'bad_request', message: 'That resumes stopped work.', disposition: 'rejected' } } })

describe('a resume word, by the newest generation of each request', () => {
  it('is sent when the stopped request has run again since, or is running again', async () => {
    openWith([['r0', 1, 'suspended'], ['r0', 2, 'completed']])
    await stageNote()
    composer.edit('continue')
    expect(await send()).toBe(true)
    openWith([['r1', 1, 'interrupted']], ['r1', 2])
    await stageNote()
    composer.edit('continue')
    expect(await send()).toBe(true)
    expect(submits).toHaveLength(2)
  })

  it('without a Resume control, says to send the word alone', async () => {
    openWith([['r0', 1, 'suspended'], ['r1', 1, 'completed']])
    expect(store.resumeTarget(store.state.views.c1)).toBeNull()
    await stageNote()
    composer.edit('resume')
    expect(await send()).toBe(false)
    expect(submits).toEqual([])
    expect(store.state.notice).toMatch(/can't take attachments\. Send it alone to resume that request/)
  })
})

describe('a send whose answer is lost', () => {
  async function sendLost(caption: string): Promise<string> {
    openWith([['r0', 1, 'completed']])
    await stageNote()
    composer.edit(caption)
    answers.push(lost)
    expect(await send()).toBe(true)
    const id = submits.at(-1)!.client_submission_id
    // Held for it: still in the tray, not offered to another send, the box free for new words.
    const [note] = composer.attachmentsFor('c1')
    expect(note?.held).toBe(id)
    expect(composer.readyAttachments('c1')).toEqual([])
    expect(composer.box.text).toBe('')
    return id
  }

  it('gets its note and caption back when the core refuses it', async () => {
    const id = await sendLost('continue')
    refused(id)
    const [note] = composer.attachmentsFor('c1')
    expect(note?.held).toBeUndefined()
    expect(note?.previewUrl).toBeTruthy()
    expect(composer.readyAttachments('c1')).toHaveLength(1)
    expect(composer.box.text).toBe('continue')
    expect(store.state.notice).toMatch(/^Not sent: That resumes stopped work\./)
    // Sent again under a new ID, only by asking.
    expect(submits).toHaveLength(1)
  })

  it('keeps words typed since when it is refused', async () => {
    const id = await sendLost('continue')
    composer.edit('newer words')
    refused(id)
    expect(composer.attachmentsFor('c1')[0]?.held).toBeUndefined()
    expect(composer.box.text).toBe('newer words')
  })

  it('lets its note go once it is accepted, by receipt or by its committed message', async () => {
    const id = await sendLost('a caption')
    store.applyReceipt({ id, settled: { ok: true, result: { disposition: 'accepted', request_id: 'r1', message_id: 'm1' } } })
    expect(composer.attachmentsFor('c1')).toEqual([])
    const next = await sendLost('another')
    store.applyEvent({ type: 'message.committed', seq: 5, at: '', cursor: '5', entity: { kind: 'message', id: 'm2' },
      payload: { conversation_id: 'c1', message: { id: 'm2', role: 'user', text: 'another', request_id: 'r2', client_submission_id: next } } })
    expect(composer.attachmentsFor('c1')).toEqual([])
    expect(composer.box.text).toBe('')
  })

  it('brings nothing back to a conversation deleted meanwhile', async () => {
    const id = await sendLost('continue')
    store.state.activeId = 'c2' // deleted from elsewhere (deleting the open one also opens a new one)
    deleted('c1')
    refused(id)
    expect(composer.attachmentsFor('c1')).toEqual([])
    expect(composer.composer.drafts.c1).toBeUndefined()
    await vi.advanceTimersByTimeAsync(400)
    expect(drafts.has('c1')).toBe(false)
  })
})
