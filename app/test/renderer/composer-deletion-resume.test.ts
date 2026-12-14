// A deleted conversation's drafts, and a resume word sent with attachments, through the window's own stores.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

type Store = typeof import('../../src/renderer/src/store')
type Composer = typeof import('../../src/renderer/src/stores/composer')

// The main process's saved drafts, as its store keeps them (test/drafts.test.ts covers the store itself).
let drafts: Map<string, string>
let submits: unknown[] = []
let store: Store
let composer: Composer

const deleted = (id: string) => store.applyEvent({ type: 'conversation.deleted', seq: 10, at: '', cursor: '10',
  entity: { kind: 'conversation', id }, payload: { conversation_id: id } })

beforeEach(async () => {
  vi.resetModules()
  vi.useFakeTimers()
  submits = []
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
    submit: async (p: unknown) => {
      submits.push(p)
      return { ok: true, result: { disposition: 'accepted', request_id: 'r_new', message_id: 'm_new', generation: 1 } }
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
