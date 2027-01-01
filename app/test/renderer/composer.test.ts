// The composer's attachments and drafts, driven through a fake bridge.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { AttachmentProgress, AttachmentRef, Result } from '../../src/shared/api'

type Composer = typeof import('../../src/renderer/src/stores/composer')

let holdDrafts = false
let heldDrafts: Array<() => void> = []
let holdBytes = false
let heldBytes: Array<() => void> = []
let failBytes = false
let throwBytes = false
let drafts: Record<string, string> = {}
let perTurn = 10

function fakeBridge() {
  const uploads: Array<{ id: string; resolve: (r: Result<AttachmentRef>) => void }> = []
  const progress: Array<(p: AttachmentProgress) => void> = []
  const calls = { cancel: [] as string[], setDraft: [] as Array<[string, string]>, attachBytes: [] as Array<{ name: string; mime: string }> }
  const api = {
    attachFiles: async (files: readonly File[]) => ({
      ok: true,
      result: { staged: files.map((f) => ({ id: `id-${f.name}`, name: f.name, mime: f.type || 'application/octet-stream', size: f.size })), errors: [] }
    }),
    pickFiles: async () => ({
      ok: true,
      result: { staged: [{ id: 'id-picked', name: 'picked.pdf', mime: 'application/pdf', size: 10 }], errors: ["shortcut.lnk isn't a regular file."] }
    }),
    attachBytes: async (p: { name: string; mime: string; data: Uint8Array }) => {
      if (throwBytes) throw new Error('bridge gone')
      calls.attachBytes.push({ name: p.name, mime: p.mime })
      if (holdBytes) await new Promise<void>((resolve) => heldBytes.push(resolve))
      if (failBytes) return { ok: false, error: { code: 'internal', message: `Couldn't keep ${p.name}.` } }
      return { ok: true, result: { id: `id-pasted-${p.name}`, name: p.name, mime: p.mime, size: p.data.length } }
    },
    uploadAttachment: (p: { id: string }) => new Promise<Result<AttachmentRef>>((resolve) => uploads.push({ id: p.id, resolve })),
    cancelAttachment: async (id: string) => {
      calls.cancel.push(id)
      return { ok: true, result: { cancelled: true } }
    },
    onAttachmentProgress: (listener: (p: AttachmentProgress) => void) => (progress.push(listener), () => undefined),
    getDraft: (id: string) => {
      const answer = { ok: true, result: { text: drafts[id] ?? (id === 'c1' ? 'saved draft' : '') } }
      if (!holdDrafts) return Promise.resolve(answer)
      return new Promise((resolve) => heldDrafts.push(() => resolve(answer)))
    },
    status: async () => ({
      ok: true,
      result: { phase: 'ready', core_instance_id: 'core', version: 'test', capabilities: [], limits: { chunk_bytes: 1024, attachment_bytes: 1 << 20, attachments_per_turn: perTurn } }
    }),
    setDraft: async (id: string, text: string) => {
      calls.setDraft.push([id, text])
      return { ok: true, result: { saved: true } }
    }
  }
  return { api, uploads, progress, calls }
}

let composer: Composer
let bridge: ReturnType<typeof fakeBridge>

const file = (name: string, size: number, type = 'text/plain'): File => new File([new Uint8Array(size)], name, { type })
const uploaded = (id: string): Result<AttachmentRef> => ({ ok: true, result: { ref: `ref-${id}`, name: id, mime: 'text/plain', size: 1 } })

async function until(check: () => boolean): Promise<void> {
  for (let i = 0; i < 300; i++) {
    if (check()) return
    await new Promise((r) => setTimeout(r, 2))
  }
  throw new Error('timed out waiting for condition')
}

beforeEach(async () => {
  vi.resetModules()
  holdDrafts = false
  heldDrafts = []
  holdBytes = false
  heldBytes = []
  failBytes = false
  throwBytes = false
  drafts = {}
  perTurn = 10
  bridge = fakeBridge()
  ;(globalThis as unknown as { window: unknown }).window = { odin: bridge.api }
  composer = await import('../../src/renderer/src/stores/composer')
})

describe('composer attachments', () => {
  it('saves Home text but holds files for a real chat, then clears the saved first message', async ({ onTestFinished }) => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    const key = 'local:home:new'
    await composer.showDraft(key, () => true)
    composer.edit('review the screenshot')
    await composer.addFiles(key, [file('a.png', 10, 'image/png')])
    await vi.advanceTimersByTimeAsync(500)
    expect(bridge.uploads).toHaveLength(0)
    expect(composer.readyAttachments(key)).toBeNull()
    expect(bridge.calls.setDraft).toEqual([[key, 'review the screenshot']])
    expect(composer.adoptHomeDraft(key, 'c2')).toBe(true)
    expect(bridge.calls.setDraft.at(-1)).toEqual([key, ''])
    await composer.showDraft('c2', () => true)
    await vi.advanceTimersByTimeAsync(500)
    expect(bridge.calls.setDraft.slice(-2)).toEqual([['c2', 'review the screenshot'], [key, '']])
    expect(composer.box.text).toBe('review the screenshot')
    expect(composer.attachmentsFor(key)).toHaveLength(0)
    const sending = composer.uploadStaged('c2')
    expect(bridge.uploads).toHaveLength(1)
    bridge.uploads[0]!.resolve(uploaded('a.png'))
    await sending
    expect(composer.readyAttachments('c2')).toEqual([{ ref: 'ref-a.png', add_to_knowledge: false }])
    composer.removeSent('c2', ['id-a.png'])
  })
  it('uploads as soon as files are added, shows progress, and holds sending until every upload is done', async () => {
    await composer.addFiles('c1', [file('a.txt', 10), file('b.txt', 20)])
    expect(bridge.uploads.map((u) => u.id)).toEqual(['id-a.txt', 'id-b.txt'])
    expect(composer.readyAttachments('c1')).toBeNull()
    bridge.progress.forEach((l) => l({ id: 'id-a.txt', sent: 5, size: 10 }))
    expect(composer.attachmentsFor('c1')[0]!.sent).toBe(5)
    for (const u of bridge.uploads) u.resolve(uploaded(u.id))
    await until(() => composer.attachmentsFor('c1').every((a) => a.status === 'ready'))
    composer.setKnowledge('c1', 'id-b.txt', true)
    expect(composer.readyAttachments('c1')).toEqual([
      { ref: 'ref-id-a.txt', add_to_knowledge: false },
      { ref: 'ref-id-b.txt', add_to_knowledge: true }
    ])
    expect(composer.readyAttachments('c2')).toEqual([]) // each conversation has its own
  })

  it('blocks sending after a failed upload until that attachment is removed', async () => {
    await composer.addFiles('c1', [file('big.bin', 30)])
    bridge.uploads[0]!.resolve({ ok: false, error: { code: 'too_large', message: 'big.bin is larger than the 25 MiB limit.' } })
    await until(() => composer.attachmentsFor('c1')[0]?.status === 'failed')
    expect(composer.attachmentsFor('c1')[0]!.error).toMatch(/larger than/)
    expect(composer.readyAttachments('c1')).toBeNull()
    composer.removeAttachment('c1', 'id-big.bin')
    expect(composer.readyAttachments('c1')).toEqual([])
  })

  it('cancels an upload that is removed while it runs, and ignores its late answer', async () => {
    await composer.addFiles('c1', [file('a.txt', 10)])
    composer.removeAttachment('c1', 'id-a.txt')
    expect(bridge.calls.cancel).toEqual(['id-a.txt'])
    bridge.uploads[0]!.resolve(uploaded('id-a.txt'))
    await new Promise((r) => setTimeout(r, 5))
    expect(composer.attachmentsFor('c1')).toEqual([])
  })

  it('attaches pasted images as bytes, and shows why a picked file was refused', async () => {
    await composer.addPasted('c1', [file('', 4, 'image/png')])
    expect(bridge.calls.attachBytes).toEqual([{ name: 'pasted-image.png', mime: 'image/png' }])
    await composer.pickFiles('c1')
    expect(composer.composer.errors).toEqual(["shortcut.lnk isn't a regular file."])
    expect(composer.attachmentsFor('c1').map((a) => a.name)).toEqual(['pasted-image.png', 'picked.pdf'])
  })
})

describe('composer drafts', () => {
  it('loads a conversation’s saved draft and saves once typing pauses', async () => {
    expect(await composer.loadDraft('c1')).toBe('saved draft')
    composer.saveDraft('c1', 'x')
    composer.saveDraft('c1', 'xy')
    expect(await composer.loadDraft('c1')).toBe('xy') // the in-memory draft wins over the stored one
    await until(() => bridge.calls.setDraft.length === 1)
    expect(bridge.calls.setDraft).toEqual([['c1', 'xy']])
  })
})

describe('review round 1: the box belongs to one conversation', () => {
  const ready = async (conversationId: string, name: string): Promise<void> => {
    await composer.addFiles(conversationId, [file(name, 5)])
    const upload = bridge.uploads.find((u) => u.id === `id-${name}`)!
    upload.resolve(uploaded(upload.id))
    await until(() => composer.attachmentsFor(conversationId).every((a) => a.status === 'ready'))
  }

  it("never sends a draft while the next conversation's draft is loading", async () => {
    let open = 'cA'
    drafts = { cA: 'A draft', cB: 'B draft' }
    await composer.showDraft('cA', () => open === 'cA')
    holdDrafts = true
    open = 'cB'
    const showing = composer.showDraft('cB', () => open === 'cB')
    const sent: string[] = []
    expect(await composer.sendBox('cB', async (text) => (sent.push(text), true))).toBe(false)
    expect(composer.box.owner).toBeNull()
    heldDrafts.forEach((release) => release())
    await showing
    expect(await composer.sendBox('cB', async (text) => (sent.push(text), true))).toBe(true)
    expect(sent).toEqual(['B draft'])
  })

  it('clears only what a late send carried: newer text and newer attachments stay', async () => {
    drafts = { cA: 'hello' }
    await composer.showDraft('cA', () => true)
    await ready('cA', 'first.txt')
    let accept!: (value: boolean) => void
    const sending = composer.sendBox('cA', () => new Promise((resolve) => (accept = resolve)))
    composer.edit('hello world')
    await ready('cA', 'second.txt')
    accept(true)
    expect(await sending).toBe(true)
    expect(composer.box.text).toBe('hello world')
    expect(composer.composer.drafts.cA).toBe('hello world')
    expect(composer.attachmentsFor('cA').map((a) => a.name)).toEqual(['second.txt'])
  })

  it("leaves the open conversation's draft alone when an earlier one's send settles late", async () => {
    let open = 'cA'
    drafts = { cA: 'for A', cB: 'for B' }
    await composer.showDraft('cA', () => open === 'cA')
    let accept!: (value: boolean) => void
    const sending = composer.sendBox('cA', () => new Promise((resolve) => (accept = resolve)))
    open = 'cB'
    await composer.showDraft('cB', () => open === 'cB')
    accept(true)
    await sending
    expect(composer.box).toMatchObject({ owner: 'cB', text: 'for B' })
    expect(composer.composer.drafts.cA).toBe('')
    expect(composer.composer.drafts.cB).toBe('for B')
  })
})

describe('review round 1: attachment limits and cleanup', () => {
  it("adds no more than the core's per-turn limit, and says how many didn't fit", async () => {
    perTurn = 2
    await composer.addFiles('c1', [file('a.txt', 1), file('b.txt', 1), file('c.txt', 1)])
    expect(composer.attachmentsFor('c1').map((a) => a.name)).toEqual(['a.txt', 'b.txt'])
    expect(composer.composer.errors.join(' ')).toMatch(/up to 2 attachments per message; 1 weren't added/)
    expect(bridge.calls.cancel).toEqual(['id-c.txt']) // the one that didn't fit is released, not left staged
  })

  it('releases what the main process holds when a failed attachment is removed', async () => {
    await composer.addFiles('c1', [file('broken.bin', 3)])
    bridge.uploads[0]!.resolve({ ok: false, error: { code: 'internal', message: "Couldn't read broken.bin." } })
    await until(() => composer.attachmentsFor('c1')[0]?.status === 'failed')
    composer.removeAttachment('c1', 'id-broken.bin')
    expect(bridge.calls.cancel).toEqual(['id-broken.bin'])
  })
})

describe('review round 2: drafts and attachment places', () => {
  const later = () => {
    let finish!: (outcome: boolean) => void
    const promise = new Promise<boolean>((resolve) => (finish = resolve))
    return { promise, finish }
  }

  it('a command that finishes late clears only the draft it came from, and only if nobody touched it', async () => {
    let open = 'cA'
    drafts = { cA: '/status', cB: 'for B' }
    await composer.showDraft('cA', () => open === 'cA')
    // Newer text in the same conversation stays.
    let command = later()
    let running = composer.runBoxCommand(() => command.promise)
    composer.edit('newer text')
    command.finish(true)
    await running
    expect(composer.box.text).toBe('newer text')
    expect(composer.composer.drafts.cA).toBe('newer text')
    // Another conversation's box and draft are never the ones cleared.
    composer.edit('/status')
    command = later()
    running = composer.runBoxCommand(() => command.promise)
    open = 'cB'
    await composer.showDraft('cB', () => open === 'cB')
    composer.edit('B, edited')
    command.finish(true)
    await running
    expect(composer.box).toMatchObject({ owner: 'cB', text: 'B, edited' })
    expect(composer.composer.drafts.cA).toBe('') // untouched since, so the command consumed it
    expect(composer.composer.drafts.cB).toBe('B, edited')
  })

  it('a refused command leaves its draft in place', async () => {
    drafts = { cA: '/model nope' }
    await composer.showDraft('cA', () => true)
    await composer.runBoxCommand(async () => false)
    expect(composer.box.text).toBe('/model nope')
  })

  it("typing while a draft loads wins, and is saved as that conversation's draft", async () => {
    drafts = { cB: 'old B draft' }
    holdDrafts = true
    const showing = composer.showDraft('cB', () => true)
    composer.edit('typed while loading')
    heldDrafts.forEach((release) => release())
    await showing
    expect(composer.box).toMatchObject({ owner: 'cB', text: 'typed while loading' })
    await until(() => bridge.calls.setDraft.some(([id, text]) => id === 'cB' && text === 'typed while loading'))
  })

  it('attachments added at the same time share the per-turn limit', async () => {
    perTurn = 1
    holdBytes = true
    const image = (name: string) => file(name, 4, 'image/png')
    const first = composer.addPasted('c1', [image('one.png')])
    const second = composer.addPasted('c1', [image('two.png')])
    await until(() => heldBytes.length === 1)
    await second // nothing left for it: refused at once, with the reason
    heldBytes.forEach((release) => release())
    await first
    expect(composer.attachmentsFor('c1').map((a) => a.name)).toEqual(['one.png'])
    expect(bridge.calls.attachBytes.map((c) => c.name)).toEqual(['one.png'])
    expect(composer.composer.errors.join(' ')).toMatch(/up to 1 attachment per message; 1 weren't added/)
  })

  it('a place is given back when its attachment fails to stage', async () => {
    perTurn = 1
    failBytes = true
    await composer.addPasted('c1', [file('broken.png', 4, 'image/png')])
    expect(composer.attachmentsFor('c1')).toHaveLength(0)
    failBytes = false
    await composer.addPasted('c1', [file('fine.png', 4, 'image/png')])
    expect(composer.attachmentsFor('c1').map((a) => a.name)).toEqual(['fine.png'])
  })
})

describe('voice note recovery', () => {
  it('keeps a playable recording in its one slot if staging refuses or throws, even on retry', async () => {
    const take = new Blob([new Uint8Array(8)], { type: 'audio/webm' })
    perTurn = 1
    expect(await composer.holdPlace('c1')).toBeNull()
    failBytes = true
    await composer.addVoiceNote('c1', take, 3)
    const note = composer.attachmentsFor('c1')[0]!
    const preview = note.previewUrl
    expect(preview).toMatch(/^blob:/)
    expect(note.error).toMatch(/^Couldn't keep Voice note .+\.webm\.$/)
    expect(await composer.holdPlace('c1')).toMatch(/already has 1/)
    failBytes = false
    throwBytes = true
    await composer.retryVoiceNote('c1', note.id)
    expect(note.error).toBe("Couldn't attach the voice note.")
    expect(bridge.uploads).toEqual([])
    throwBytes = false
    const retry = composer.retryVoiceNote('c1', note.id)
    await composer.retryVoiceNote('c1', note.id)
    await until(() => bridge.uploads.length === 1)
    bridge.uploads[0]!.resolve(uploaded('retry'))
    await retry
    expect(composer.attachmentsFor('c1')).toEqual([expect.objectContaining({ previewUrl: preview, seconds: 3, status: 'ready' })])
    expect(composer.readyAttachments('c1')).toEqual([{ ref: 'ref-retry', voice_note: true, add_to_knowledge: false }])
    composer.removeAttachment('c1', note.id)
    expect(await composer.holdPlace('c1')).toBeNull()
  })

  it('does not upload or resurrect a take deleted while the retry is staging', async () => {
    await composer.addVoiceNote('c1', new Blob(['take']), 3)
    bridge.uploads[0]!.resolve({ ok: false, error: { code: 'not_connected', disposition: 'not_dispatched', message: 'Offline' } })
    const note = composer.attachmentsFor('c1')[0]!
    await until(() => note.status === 'failed')
    holdBytes = true
    const retry = composer.retryVoiceNote('c1', note.id)
    await until(() => heldBytes.length === 1)
    composer.forgetConversation('c1')
    heldBytes[0]!()
    await retry
    expect(bridge.calls.cancel).toHaveLength(2)
    expect(bridge.uploads).toHaveLength(1)
    expect(composer.attachmentsFor('c1')).toEqual([])
  })

  it('does not restage an uncertain upload under a new identity', async () => {
    await composer.addVoiceNote('c1', new Blob(['take']), 3)
    bridge.uploads[0]!.resolve({ ok: false, error: { code: 'receipt_expired', disposition: 'outcome_unknown', message: 'Unknown' } })
    const note = composer.attachmentsFor('c1')[0]!
    await until(() => note.status === 'failed')
    await composer.retryVoiceNote('c1', note.id)
    expect(bridge.calls.attachBytes).toHaveLength(1)
    expect(note.previewUrl).toMatch(/^blob:/)
    expect(composer.readyAttachments('c1')).toBeNull()
    composer.removeAttachment('c1', note.id)
  })
})

describe('review round 3: a paste that fails part-way gives its places back', () => {
  const image = (name: string, readable = true): File => {
    const file = new File([new Uint8Array(4)], name, { type: 'image/png' })
    if (!readable) Object.defineProperty(file, 'arrayBuffer', { value: () => Promise.reject(new Error('clipboard gone')) })
    return file
  }

  it('keeps going past an image it can\'t read, says which, and leaves every place free again', async () => {
    perTurn = 2
    await composer.addPasted('c1', [image('broken.png', false), image('also-broken.png', false)])
    expect(composer.attachmentsFor('c1')).toHaveLength(0)
    expect(composer.composer.errors.join(' ')).toMatch(/Couldn't attach broken\.png.*Couldn't attach also-broken\.png/)
    await composer.addPasted('c1', [image('one.png'), image('two.png')])
    expect(composer.attachmentsFor('c1').map((a) => a.name)).toEqual(['one.png', 'two.png'])
  })

  it('gives back the places of images it never reached when staging throws', async () => {
    perTurn = 2
    throwBytes = true
    await composer.addPasted('c1', [image('a.png'), image('b.png')]).catch(() => undefined)
    throwBytes = false
    await composer.addPasted('c1', [image('c.png'), image('d.png')])
    expect(composer.attachmentsFor('c1').map((a) => a.name)).toEqual(['c.png', 'd.png'])
  })
  it('says so when the picker fails or refuses, and is ready again at once', async () => {
    await composer.stageForBox('c1', async () => {
      expect(composer.composer.staging.c1).toBe(1)
      throw new Error('the window closed')
    })
    expect(composer.composer.errors).toEqual(['Could not add that attachment.'])
    expect(composer.composer.staging).toEqual({})
    Object.assign(bridge.api, { pickFiles: async () => ({ ok: false, error: { code: 'internal', message: 'The file picker could not open.' } }) })
    await composer.pickFiles('c1')
    expect(composer.composer.errors).toEqual(['The file picker could not open.'])
    expect(composer.attachmentsFor('c1')).toEqual([])
  })

  it('never puts a start page draft over words that wait in the chat', () => {
    composer.box.owner = composer.HOME_DRAFT
    composer.box.text = 'from the start page'
    composer.composer.drafts.c1 = 'already here'
    expect(composer.adoptHomeDraft(composer.HOME_DRAFT, 'c1')).toBe(false)
    expect(composer.composer.drafts.c1).toBe('already here')
    expect(composer.box.text).toBe('from the start page')
  })
})
