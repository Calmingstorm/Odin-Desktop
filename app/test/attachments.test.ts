import { EventEmitter } from 'node:events'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'
import type { AttachmentProgress, CoreEvent } from '../src/shared/api'
import { AttachmentManager, mimeFor, type AttachmentLimits } from '../src/main/attachments'
import { Broker, type Settled } from '../src/main/broker'
import { startFixture, waitFor, type FixtureCore } from './fixture-harness'

const cleanups: Array<() => Promise<void> | void> = []
afterEach(async () => {
  for (const fn of cleanups.splice(0).reverse()) await fn()
})

async function setup(limits: AttachmentLimits = { attachment_bytes: 25 * 1024 * 1024, chunk_bytes: 512 * 1024 }) {
  const core: FixtureCore = await startFixture()
  cleanups.push(() => core.stop())
  const broker = new Broker({
    socketPath: core.paths.socketPath,
    readToken: () => readFileSync(core.paths.tokenPath, 'utf8').trim(),
    profileId: 'default',
    clientVersion: 'test',
    reconnectDelaysMs: [50]
  })
  const events: CoreEvent[] = []
  broker.on('event', (e: CoreEvent) => events.push(e))
  broker.connect()
  cleanups.push(() => broker.close())
  await waitFor(() => broker.linkState === 'ready')
  await broker.subscribe()
  const created = (await broker.request('conversations.create', {})) as { ok: true; result: { conversation: { id: string } } }
  const dir = mkdtempSync(join(tmpdir(), 'odin-attach-'))
  cleanups.push(() => rmSync(dir, { recursive: true, force: true }))
  const manager = new AttachmentManager(broker, () => limits)
  return { broker, events, manager, conversationId: created.result.conversation.id, dir }
}

describe('attachment manager against the fixture core', () => {
  it('uploads a file in chunks, verified by digest, and sends it with a message', async () => {
    const { broker, events, manager, conversationId, dir } = await setup()
    const path = join(dir, 'notes.txt')
    writeFileSync(path, Buffer.alloc(1_300_000, 'a'))
    const progress: number[] = []
    manager.on('progress', (p: AttachmentProgress) => progress.push(p.sent))
    const staged = await manager.stagePath(path)
    expect(staged).toMatchObject({ ok: true, result: { name: 'notes.txt', mime: 'text/plain', size: 1_300_000 } })
    if (!staged.ok) return
    const uploaded = await manager.upload(staged.result.id, conversationId)
    expect(uploaded.ok).toBe(true)
    if (!uploaded.ok) return
    expect(progress).toEqual([524_288, 1_048_576, 1_300_000])

    const sub = crypto.randomUUID()
    const sent = await broker.request('submission.send', { client_submission_id: sub, conversation_id: conversationId, text: '', attachments: [{ ref: uploaded.result.ref, add_to_knowledge: true }] }, sub)
    expect(sent.ok).toBe(true)
    await waitFor(() => events.some((e) => e.type === 'request.completed'))
    const user = events.find((e) => e.type === 'message.committed' && (e.payload.message as { role: string }).role === 'user')
    expect((user?.payload.message as { attachments: unknown[] }).attachments).toEqual([{ ref: uploaded.result.ref, name: 'notes.txt', mime: 'text/plain', size: 1_300_000 }])
    const reply = events.find((e) => e.type === 'message.committed' && (e.payload.message as { role: string }).role === 'assistant')
    expect((reply?.payload.message as { text: string }).text).toContain('notes.txt (1300000 bytes), added to knowledge')
  })

  it('refuses before any byte moves: too large, an unsupported type, a folder, or a relative path', async () => {
    const { manager, conversationId, dir } = await setup({ attachment_bytes: 10, chunk_bytes: 4 })
    writeFileSync(join(dir, 'big.bin'), Buffer.alloc(11))
    expect(await manager.stagePath(join(dir, 'big.bin'))).toMatchObject({ ok: false, error: { code: 'too_large' } })
    mkdirSync(join(dir, 'folder'))
    expect(await manager.stagePath(join(dir, 'folder'))).toMatchObject({ ok: false, error: { code: 'unsupported_type' } })
    expect(await manager.stagePath('relative.txt')).toMatchObject({ ok: false, error: { code: 'bad_request' } })
    writeFileSync(join(dir, 'tool.exe'), Buffer.alloc(5))
    const staged = await manager.stagePath(join(dir, 'tool.exe'))
    expect(staged.ok).toBe(true)
    if (staged.ok) expect(await manager.upload(staged.result.id, conversationId)).toMatchObject({ ok: false, error: { code: 'unsupported_type' } })
  })

  it('stops an upload between chunks when it is cancelled', async () => {
    const { manager, conversationId, dir } = await setup({ attachment_bytes: 1024 * 1024, chunk_bytes: 1024 })
    writeFileSync(join(dir, 'slow.bin'), Buffer.alloc(200 * 1024))
    const staged = await manager.stagePath(join(dir, 'slow.bin'))
    if (!staged.ok) throw new Error('not staged')
    manager.once('progress', () => manager.cancel(staged.result.id))
    expect(await manager.upload(staged.result.id, conversationId)).toMatchObject({ ok: false, error: { code: 'cancelled' } })
    expect(await manager.upload(staged.result.id, conversationId)).toMatchObject({ ok: false, error: { code: 'not_found' } })
  })

  it('uploads bytes that have no file behind them, such as a pasted image', async () => {
    const { manager, conversationId } = await setup()
    const staged = manager.stageBytes('pasted-image.png', 'image/png', Buffer.from([137, 80, 78, 71, 1, 2, 3]))
    if (!staged.ok) throw new Error('not staged')
    expect(await manager.upload(staged.result.id, conversationId)).toMatchObject({ ok: true, result: { name: 'pasted-image.png', mime: 'image/png', size: 7 } })
  })

  it('guesses types from the file name, and calls the rest octet streams', () => {
    expect(mimeFor('photo.JPG')).toBe('image/jpeg')
    expect(mimeFor('report.pdf')).toBe('application/pdf')
    expect(mimeFor('mystery')).toBe('application/octet-stream')
  })
})

describe('recording reconnect', () => {
  // The development fixture does not implement the real core's client_attachment_id binding or tombstones.
  function recording(lose: 'check' | 'begin' | 'commit' | 'throw' = 'commit') {
    const calls: Array<{ method: string; params: Record<string, unknown>; id?: string }> = []
    const events = new EventEmitter()
    let active: string | null = 'u1'
    const core = {
      on: events.on.bind(events),
      async request(method: string, params: Record<string, unknown> = {}, id?: string): Promise<Settled> {
        calls.push({ method, params, id })
        if (method === 'attachments.begin' && ((lose === 'check' && calls.length === 4) || (lose === 'begin' && calls.length === 1))) {
          return { ok: false, error: { code: 'no_receipt', message: 'Lost again', disposition: 'outcome_unknown' } }
        }
        if (method === 'attachments.begin') return active
          ? { ok: true, result: { upload_id: active, chunk_bytes: 8 } }
          : { ok: false, error: { code: 'expired', message: 'Upload is no longer available', disposition: 'rejected' } }
        if (method === 'attachments.commit' && lose === 'throw') throw new Error('Transport closed')
        if (method === 'attachments.commit') return { ok: false, error: { code: 'no_receipt', message: 'Pending', disposition: 'outcome_unknown' } }
        if (method === 'attachments.cancel' && params.upload_id === active) active = null
        return { ok: true, result: {} }
      }
    }
    const manager = new AttachmentManager(core, () => ({ attachment_bytes: 1024, chunk_bytes: 8 }))
    const staged = manager.stageBytes('note.webm', 'audio/webm', Buffer.from('take'))
    if (!staged.ok) throw new Error('not staged')
    const { id } = staged.result
    const upload = manager.upload(id, 'c1')
    const commit = () => calls.find((c) => c.method === 'attachments.commit')
    const receipt = (commandId = commit()?.id, settled: Settled = {
      ok: true, result: { attachment: { ref: 'original', name: 'note.webm', mime: 'audio/webm', size: 4 } }
    }) => events.emit('receipt', { id: commandId, settled })
    return { manager, id, upload, calls, commit, receipt, expire: (replacement: string | null = null) => { active = replacement } }
  }

  it('offers a new attempt rather than sending an expired recording under a replacement upload ID', async () => {
    const { upload, calls, commit, receipt, expire } = recording()
    await waitFor(() => !!commit())
    expire('u2')
    receipt()
    await expect(upload).resolves.toMatchObject({ ok: false, error: {
      code: 'expired', message: 'The original upload is no longer available.', disposition: 'not_dispatched'
    } })
    expect(calls.map(({ method }) => method)).toEqual([
      'attachments.begin', 'attachments.chunk', 'attachments.commit', 'attachments.begin', 'attachments.cancel'
    ])
    expect(calls.at(-1)?.params).toEqual({ upload_id: 'u1' })
  })

  it('reports the failed voice note and cancels the begun upload if committing throws', async () => {
    const { manager, id, upload, calls } = recording('throw')
    await expect(upload).resolves.toMatchObject({ ok: false, error: { message: "Couldn't attach note.webm." } })
    expect(calls.at(-1)).toMatchObject({ method: 'attachments.cancel', params: { upload_id: 'u1' } })
    await expect(manager.upload(id, 'c1')).resolves.toMatchObject({ ok: false, error: { code: 'not_found' } })
  })

  it('forgets a voice note removed before its retry starts without sending any bytes', async () => {
    const calls: string[] = []
    const manager = new AttachmentManager({ request: async (method) => {
      calls.push(method)
      return { ok: true, result: {} }
    } }, () => ({ attachment_bytes: 1024, chunk_bytes: 8 }))
    const staged = manager.stageBytes('note.webm', 'audio/webm', Buffer.from('take'))
    if (!staged.ok) throw new Error('not staged')
    await manager.cancel(staged.result.id)
    await expect(manager.upload(staged.result.id, 'c1')).resolves.toMatchObject({
      ok: false, error: { code: 'not_found', message: 'That attachment is gone; attach it again.' }
    })
    expect(calls).toEqual([])
  })

  it('waits for the original commit, checks that exact upload is still active and keeps it removable', async () => {
    const { manager, id, upload, calls, commit, receipt } = recording()
    await waitFor(() => !!commit())
    expect(commit()?.id).toBeTruthy()
    receipt('another-command')
    await Promise.resolve()
    expect(calls.map((c) => c.method)).toEqual(['attachments.begin', 'attachments.chunk', 'attachments.commit'])
    expect(await manager.upload(id, 'c1')).toMatchObject({ ok: false, error: { code: 'busy' } })
    receipt()
    await expect(upload).resolves.toMatchObject({ ok: true, result: { ref: 'original' } })
    expect(calls[3]).toMatchObject({ method: 'attachments.begin', params: calls[0]!.params })
    expect(calls[3]!.id).not.toBe(calls[0]!.id)
    expect(calls).toHaveLength(4)
    await manager.cancel(id)
    expect(calls.at(-1)).toMatchObject({ method: 'attachments.cancel', params: { upload_id: 'u1' } })
  })

  it('removal wins even while the commit is missing', async () => {
    const { manager, id, upload, calls, commit, receipt } = recording()
    await waitFor(() => !!commit())
    await manager.cancel(id)
    await expect(upload).resolves.toMatchObject({ ok: false, error: { code: 'cancelled' } })
    expect(await manager.upload(id, 'c1')).toMatchObject({ ok: false, error: { code: 'not_found' } })
    receipt()
    expect(calls.map((c) => c.method)).toEqual(['attachments.begin', 'attachments.chunk', 'attachments.commit', 'attachments.cancel'])
  })

  it.each(['expired', 'removed'])('rechecks after a second lost reply unless removed: %s', async (outcome) => {
    const { manager, id, upload, calls, commit, receipt, expire } = recording('check')
    await waitFor(() => !!commit())
    receipt()
    await waitFor(() => calls.length === 4)
    if (outcome === 'removed') {
      await manager.cancel(id)
      await expect(upload).resolves.toMatchObject({ ok: false, error: { code: 'cancelled' } })
    } else expire()
    receipt(calls[3]!.id, { ok: true, result: { upload_id: 'u1' } })
    if (outcome === 'expired') {
      await expect(upload).resolves.toMatchObject({ ok: false, error: { code: 'expired' } })
      expect(calls[4]).toMatchObject({ method: 'attachments.begin', params: calls[0]!.params })
      expect(calls[4]!.id).not.toBe(calls[3]!.id)
    } else expect(calls).toHaveLength(5)
    expect(calls.at(-1)).toMatchObject({ method: 'attachments.cancel', params: { upload_id: 'u1' } })
  })

  it('allows retry after a pruned begin receipt without having transferred bytes', async () => {
    const { upload, calls, receipt } = recording('begin')
    receipt(calls[0]!.id, { ok: false, error: { code: 'receipt_expired', disposition: 'outcome_unknown', message: 'Pruned' } })
    await expect(upload).resolves.toMatchObject({ ok: false, error: { code: 'expired', disposition: 'not_dispatched' } })
    expect(calls).toHaveLength(1)
  })

  it('allows another upload after a pruned commit receipt only once the core confirms expiry', async () => {
    const { upload, calls, commit, receipt, expire } = recording()
    await waitFor(() => !!commit())
    expire()
    receipt(commit()!.id, { ok: false, error: { code: 'receipt_expired', disposition: 'outcome_unknown', message: 'Pruned' } })
    await expect(upload).resolves.toMatchObject({ ok: false, error: { code: 'expired', disposition: 'rejected' } })
    expect(calls[3]).toMatchObject({ method: 'attachments.begin', params: calls[0]!.params })
  })

  it('never offers a replayed reference after the core discarded the upload', async () => {
    const { upload, commit, receipt, expire } = recording()
    await waitFor(() => !!commit())
    expire()
    receipt()
    await expect(upload).resolves.toMatchObject({ ok: false, error: { code: 'expired' } })
  })
})

describe('review round 1: attachment cancellation and cleanup', () => {
  /** The broker, with every request recorded and an optional hook after an answer or a forced failure. */
  function spy(
    broker: Broker,
    options: { after?: (method: string, params: Record<string, unknown>) => void; fail?: (method: string) => boolean } = {}
  ) {
    const methods: string[] = []
    const requester = {
      request: async (method: string, params?: Record<string, unknown>, id?: string) => {
        methods.push(method)
        if (options.fail?.(method)) {
          return { ok: false as const, error: { code: 'internal', message: 'the link dropped', disposition: 'not_dispatched' } }
        }
        const answer = await broker.request(method, params, id)
        options.after?.(method, params ?? {})
        return answer
      }
    }
    return { requester, methods }
  }

  it('never commits after a cancel that came during the last chunk, and cancels the upload in the core', async () => {
    const { broker, conversationId, dir } = await setup()
    const path = join(dir, 'two-chunks.txt')
    writeFileSync(path, 'abcdefgh')
    let manager!: AttachmentManager
    let id = ''
    const { requester, methods } = spy(broker, {
      after: (method, params) => {
        if (method === 'attachments.chunk' && params.offset === 4) manager.cancel(id)
      }
    })
    manager = new AttachmentManager(requester, () => ({ attachment_bytes: 1024, chunk_bytes: 4 }))
    const staged = await manager.stagePath(path)
    if (!staged.ok) throw new Error('not staged')
    id = staged.result.id
    expect(await manager.upload(id, conversationId)).toMatchObject({ ok: false, error: { code: 'cancelled' } })
    expect(methods).toEqual(['attachments.begin', 'attachments.chunk', 'attachments.chunk', 'attachments.cancel'])
  })

  it('cancels the upload in the core after a failed chunk, and forgets the staged bytes', async () => {
    const { broker, conversationId } = await setup()
    const { requester, methods } = spy(broker, { fail: (method) => method === 'attachments.chunk' })
    const manager = new AttachmentManager(requester, () => ({ attachment_bytes: 1024, chunk_bytes: 4 }))
    const staged = manager.stageBytes('pasted.png', 'image/png', Buffer.from('12345678'))
    if (!staged.ok) throw new Error('not staged')
    expect(await manager.upload(staged.result.id, conversationId)).toMatchObject({ ok: false, error: { message: 'the link dropped' } })
    expect(methods).toEqual(['attachments.begin', 'attachments.chunk', 'attachments.cancel'])
    expect(await manager.upload(staged.result.id, conversationId)).toMatchObject({ ok: false, error: { code: 'not_found' } })
  })

  it('cancels the begun upload even if chunk transport and cancellation both throw', async () => {
    const methods: string[] = []
    const manager = new AttachmentManager({
      request: async (method) => {
        methods.push(method)
        if (method === 'attachments.begin') return { ok: true, result: { upload_id: 'u_real', chunk_bytes: 4 } }
        throw new Error('transport unavailable')
      }
    }, () => ({ attachment_bytes: 1024, chunk_bytes: 4 }))
    const staged = manager.stageBytes('notes.txt', 'text/plain', Buffer.from('abcdefgh'))
    if (!staged.ok) throw new Error('not staged')
    expect(await manager.upload(staged.result.id, 'c_real')).toMatchObject({ ok: false, error: { code: 'internal' } })
    expect(methods).toEqual(['attachments.begin', 'attachments.chunk', 'attachments.cancel'])
    expect(await manager.upload(staged.result.id, 'c_real')).toMatchObject({ ok: false, error: { code: 'not_found' } })
  })

  it('removing a committed attachment before Send discards it in the core, once; a removal during the commit too', async () => {
    const { broker, conversationId } = await setup()
    let manager!: AttachmentManager
    let id = ''
    let cancelDuringCommit = false
    const sent: Array<[string, Record<string, unknown>]> = []
    const { requester, methods } = spy(broker, {
      after: (method, params) => {
        sent.push([method, params])
        if (method === 'attachments.commit' && cancelDuringCommit) void manager.cancel(id)
      }
    })
    manager = new AttachmentManager(requester, () => ({ attachment_bytes: 1024, chunk_bytes: 4 }))
    const staged = manager.stageBytes('Voice note.webm', 'audio/webm', Buffer.from('abcdefgh'))
    if (!staged.ok) throw new Error('not staged')
    id = staged.result.id
    expect(await manager.upload(id, conversationId)).toMatchObject({ ok: true })
    const begun = sent.find(([method]) => method === 'attachments.commit')![1].upload_id
    await manager.cancel(id)
    expect(sent.at(-1)).toEqual(['attachments.cancel', { upload_id: begun }])
    // Forgotten once discarded: a second removal asks nothing more.
    await manager.cancel(id)
    expect(methods.filter((m) => m === 'attachments.cancel')).toHaveLength(1)
    // Removed while its commit was on the way: the committed upload is discarded, never handed to the window.
    cancelDuringCommit = true
    const late = manager.stageBytes('Voice note.webm', 'audio/webm', Buffer.from('ijkl'))
    if (!late.ok) throw new Error('not staged')
    id = late.result.id
    expect(await manager.upload(id, conversationId)).toMatchObject({ ok: false, error: { code: 'cancelled' } })
    expect(methods.slice(-2)).toEqual(['attachments.commit', 'attachments.cancel'])
  })

  it('a removal after Send is refused by the core and changes nothing; the remembered uploads are bounded', async () => {
    const methods: string[] = []
    let n = 0
    const manager = new AttachmentManager({
      request: async (method, params) => {
        methods.push(method)
        if (method === 'attachments.begin') return { ok: true, result: { upload_id: `u${++n}`, chunk_bytes: 64 } }
        if (method === 'attachments.commit') return { ok: true, result: { attachment: { ref: `r_${params?.upload_id}` } } }
        // The core keeps an attachment a message has taken.
        if (method === 'attachments.cancel') throw new Error('Attachment belongs to an admitted submission')
        return { ok: true, result: {} }
      }
    }, () => ({ attachment_bytes: 1024, chunk_bytes: 64 }))
    const ids: string[] = []
    for (let i = 0; i < 2_049; i++) {
      const staged = manager.stageBytes(`n${i}.txt`, 'text/plain', Buffer.from('x'))
      if (!staged.ok) throw new Error('not staged')
      ids.push(staged.result.id)
      expect((await manager.upload(staged.result.id, 'c1')).ok).toBe(true)
    }
    await expect(manager.cancel(ids.at(-1)!)).resolves.toBeUndefined()
    expect(methods.at(-1)).toBe('attachments.cancel')
    // The oldest was forgotten: removing it asks the core nothing.
    const before = methods.length
    await manager.cancel(ids[0]!)
    expect(methods).toHaveLength(before)
  })

  it('attaches an empty file, as Odin does', async () => {
    const { manager, conversationId, dir } = await setup()
    const path = join(dir, 'empty.txt')
    writeFileSync(path, '')
    const staged = await manager.stagePath(path)
    expect(staged).toMatchObject({ ok: true, result: { size: 0 } })
    if (!staged.ok) return
    expect(await manager.upload(staged.result.id, conversationId)).toMatchObject({ ok: true, result: { size: 0 } })
  })
})

