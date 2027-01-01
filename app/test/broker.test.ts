import { createServer, type Server, type Socket } from 'node:net'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { CoreEvent } from '../src/shared/api'
import { Broker } from '../src/main/broker'
import { FrameDecoder, encodeFrame } from '../src/main/framing'
import { startFixture, waitFor, type FixtureCore } from './fixture-harness'

const cleanups: Array<() => Promise<void> | void> = []
afterEach(async () => {
  for (const fn of cleanups.splice(0).reverse()) await fn()
})

async function connectedBroker(core: FixtureCore, overrides: Partial<ConstructorParameters<typeof Broker>[0]> = {}) {
  const broker = new Broker({
    socketPath: core.paths.socketPath,
    readToken: () => readFileSync(core.paths.tokenPath, 'utf8').trim(),
    profileId: 'default',
    clientVersion: 'test',
    reconnectDelaysMs: [50],
    ...overrides
  })
  const events: CoreEvent[] = []
  broker.on('event', (e: CoreEvent) => events.push(e))
  broker.connect()
  cleanups.push(() => broker.close())
  await waitFor(() => broker.linkState === 'ready')
  await broker.subscribe()
  return { broker, events }
}

async function withFixture(): Promise<FixtureCore> {
  const core = await startFixture()
  cleanups.push(() => core.stop())
  return core
}

function uuid(): string {
  return crypto.randomUUID()
}

describe('broker against the fixture core', () => {
  it('handshakes, submits, and receives committed messages and tool activity', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const status = await broker.request('status.get')
    expect(status).toMatchObject({ ok: true, result: { phase: 'ready' } })

    const created = await broker.request('conversations.create', { title: 'T' })
    expect(created.ok).toBe(true)
    const cid = (created as { result: { conversation: { id: string } } }).result.conversation.id
    const sub = uuid()
    const sent = await broker.request('submission.send', { client_submission_id: sub, conversation_id: cid, text: 'hi' }, sub)
    expect(sent).toMatchObject({ ok: true, result: { disposition: 'accepted' } })

    await waitFor(() => events.some((e) => e.type === 'request.completed'))
    const types = events.map((e) => e.type)
    expect(types).toEqual(expect.arrayContaining(['message.committed', 'request.started', 'tool.started', 'tool.settled', 'request.completed']))
    const user = events.find((e) => e.type === 'message.committed' && (e.payload.message as { role: string }).role === 'user')
    expect((user?.payload.message as { client_submission_id?: string }).client_submission_id).toBe(sub)
    const reply = events.find((e) => e.type === 'message.committed' && (e.payload.message as { role: string }).role === 'assistant')
    expect((reply?.payload.message as { text: string }).text).toBe('Echo: hi')
  })

  it('admits a submission once, however many times the same ID is sent', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const created = (await broker.request('conversations.create', {})) as { ok: true; result: { conversation: { id: string } } }
    const cid = created.result.conversation.id
    const sub = uuid()
    const first = await broker.request('submission.send', { client_submission_id: sub, conversation_id: cid, text: 'once' }, sub)
    const again = await broker.request('submission.send', { client_submission_id: sub, conversation_id: cid, text: 'once' }, uuid())
    expect(first).toEqual(again)
    await waitFor(() => events.some((e) => e.type === 'request.completed'))
    const userMessages = events.filter((e) => e.type === 'message.committed' && (e.payload.message as { role: string }).role === 'user')
    expect(userMessages).toHaveLength(1)
  })

  it('stops the exact running task and reports requested, then confirmed', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const cid = ((await broker.request('conversations.create', {})) as { ok: true; result: { conversation: { id: string } } }).result.conversation.id
    const sub = uuid()
    const sent = (await broker.request('submission.send', { client_submission_id: sub, conversation_id: cid, text: 'slow task' }, sub)) as {
      ok: true
      result: { request_id: string }
    }
    await waitFor(() => events.some((e) => e.type === 'request.started'))
    const stale = await broker.request('control.stop', { control_command_id: uuid(), conversation_id: cid, request_id: sent.result.request_id, generation: 99 })
    expect(stale).toMatchObject({ ok: false, error: { code: 'stale_binding' } })
    const command = uuid()
    const stop = await broker.request('control.stop', { control_command_id: command, conversation_id: cid, request_id: sent.result.request_id, generation: 1 }, command)
    expect(stop).toMatchObject({ ok: true, result: { disposition: 'requested' } })
    await waitFor(() => events.some((e) => e.type === 'request.cancelled'))
    const receipt = events.find((e) => e.type === 'control.receipt' && e.payload.control_command_id === command)
    expect(receipt?.payload).toMatchObject({ kind: 'stop', disposition: 'confirmed' })
  })

  it('queues a steer into the running task and reports when it was consumed', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const cid = ((await broker.request('conversations.create', {})) as { ok: true; result: { conversation: { id: string } } }).result.conversation.id
    const sub = uuid()
    const sent = (await broker.request('submission.send', { client_submission_id: sub, conversation_id: cid, text: 'slow work' }, sub)) as {
      ok: true
      result: { request_id: string }
    }
    await waitFor(() => events.some((e) => e.type === 'request.started'))
    const command = uuid()
    const steer = await broker.request('control.steer', { control_command_id: command, conversation_id: cid, request_id: sent.result.request_id, generation: 1, text: 'use the other host' }, command)
    expect(steer).toMatchObject({ ok: true, result: { disposition: 'queued' } })
    await waitFor(() => events.some((e) => e.type === 'control.receipt' && e.payload.control_command_id === command && e.payload.disposition === 'consumed'))
    const stop = uuid()
    await broker.request('control.stop', { control_command_id: stop, conversation_id: cid, request_id: sent.result.request_id, generation: 1 }, stop)
    const receipts = events.filter((e) => e.type === 'control.receipt' && e.payload.control_command_id === command)
    expect(receipts.map((e) => e.payload.disposition)).toEqual(['queued', 'consumed'])
    expect(receipts[0]!.payload).toMatchObject({ kind: 'steer', text: 'use the other host' })
    expect(receipts[1]!.payload).not.toHaveProperty('text')
  })

  it('catches up after a dropped connection without duplicating events', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const cid = ((await broker.request('conversations.create', {})) as { ok: true; result: { conversation: { id: string } } }).result.conversation.id
    const sub = uuid()
    await broker.request('submission.send', { client_submission_id: sub, conversation_id: cid, text: 'slow drop test' }, sub)
    await waitFor(() => events.some((e) => e.type === 'tool.settled'))
    ;(broker as unknown as { socket: Socket }).socket.destroy()
    await waitFor(() => broker.linkState === 'reconnecting')
    await waitFor(() => broker.linkState === 'ready')
    const stop = uuid()
    const started = events.find((e) => e.type === 'request.started')!
    await broker.request('control.stop', { control_command_id: stop, conversation_id: cid, request_id: String(started.payload.request_id), generation: 1 }, stop)
    await waitFor(() => events.some((e) => e.type === 'request.cancelled'))
    const seqs = events.map((e) => e.seq)
    expect(new Set(seqs).size).toBe(seqs.length)
    expect([...seqs].sort((a, b) => a - b)).toEqual(seqs)
    // Every event from the first to the last arrived, including those emitted while disconnected.
    const first = seqs[0]!
    const last = seqs[seqs.length - 1]!
    expect(seqs).toHaveLength(last - first + 1)
  })

  it('refuses a client with the wrong token', async () => {
    const core = await withFixture()
    const broker = new Broker({
      socketPath: core.paths.socketPath,
      readToken: () => '0'.repeat(64),
      profileId: 'default',
      clientVersion: 'test',
      reconnectDelaysMs: [5_000]
    })
    const byes: string[] = []
    broker.on('bye', (reason: string) => byes.push(reason))
    broker.connect()
    cleanups.push(() => broker.close())
    await waitFor(() => byes.length > 0)
    expect(byes[0]).toBe('unauthorized')
    expect(broker.linkState).not.toBe('ready')
  })

  it('shuts down when the app’s end of the parent-link pipe closes', async () => {
    const core = await withFixture()
    const exited = new Promise<number | null>((r) => core.child.once('exit', (code) => r(code)))
    core.child.stdin?.end()
    expect(await exited).toBe(0)
  })
})

describe('broker receipts', () => {
  it('re-sends an unanswered command with the same ID after reconnecting, and surfaces the late receipt', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'odin-fake-core-'))
    const socketPath = join(dir, 'core.sock')
    const seenIds: string[] = []
    let connection = 0
    const server: Server = createServer((socket) => {
      connection += 1
      const mine = connection
      const decoder = new FrameDecoder()
      socket.on('data', (chunk) => {
        for (const frame of decoder.push(chunk)) {
          if (frame.t === 'hello') {
            socket.write(encodeFrame({ t: 'welcome', protocol: { major: 0, minor: 1 }, core: { instance_id: 'fake', version: '0' }, profile_id: 'default', capabilities: [], features: [], max_frame: 4194304, event_high: '0' }))
          } else if (frame.t === 'req') {
            seenIds.push(String(frame.id))
            // First connection: swallow the command (the receipt is "lost") and drop the link.
            if (mine === 1) setTimeout(() => socket.destroy(), 150)
            else socket.write(encodeFrame({ t: 'res', id: frame.id, ok: true, result: { disposition: 'accepted' } }))
          }
        }
      })
    })
    await new Promise<void>((r) => server.listen(socketPath, () => r()))
    cleanups.push(() => {
      server.close()
      rmSync(dir, { recursive: true, force: true })
    })

    const broker = new Broker({ socketPath, readToken: () => 'x'.repeat(64), profileId: 'default', clientVersion: 'test', requestTimeoutMs: 100, reconnectDelaysMs: [50] })
    const receipts: Array<{ id: string }> = []
    broker.on('receipt', (r: { id: string }) => receipts.push(r))
    broker.connect()
    cleanups.push(() => broker.close())
    await waitFor(() => broker.linkState === 'ready')

    const id = crypto.randomUUID()
    const first = await broker.request('submission.send', { client_submission_id: id }, id)
    expect(first).toMatchObject({ ok: false, error: { code: 'no_receipt', disposition: 'outcome_unknown' } })
    expect(broker.unreceiptedCount).toBe(1)

    await waitFor(() => receipts.length === 1, 5_000)
    expect(receipts[0]!.id).toBe(id)
    expect(seenIds).toEqual([id, id])
    expect(broker.unreceiptedCount).toBe(0)
  })
})

describe('broker subscription', () => {
  async function fakeCore(onSubscribe: (connection: number) => Record<string, unknown>) {
    const dir = mkdtempSync(join(tmpdir(), 'odin-fake-core-'))
    const socketPath = join(dir, 'core.sock')
    const subscribes: number[] = []
    const sockets: Socket[] = []
    let connection = 0
    const server: Server = createServer((socket) => {
      connection += 1
      const mine = connection
      sockets.push(socket)
      const decoder = new FrameDecoder()
      socket.on('data', (chunk) => {
        for (const frame of decoder.push(chunk)) {
          if (frame.t === 'hello') {
            socket.write(encodeFrame({ t: 'welcome', protocol: { major: 0, minor: 2 }, core: { instance_id: 'fake', version: '0' }, profile_id: 'default', capabilities: [], features: [], max_frame: 4194304, event_high: '0' }))
          } else if (frame.t === 'req' && frame.method === 'events.subscribe') {
            subscribes.push(mine)
            socket.write(encodeFrame({ t: 'res', id: frame.id, ok: true, result: onSubscribe(mine) }))
          }
        }
      })
    })
    await new Promise<void>((r) => server.listen(socketPath, () => r()))
    cleanups.push(() => {
      for (const s of sockets) s.destroy()
      server.close()
      rmSync(dir, { recursive: true, force: true })
    })
    const broker = new Broker({ socketPath, readToken: () => 'x'.repeat(64), profileId: 'default', clientVersion: 'test', reconnectDelaysMs: [50] })
    cleanups.push(() => broker.close())
    return { broker, subscribes }
  }

  it('allows the 30-second Windows probe to finish without extending other requests', async () => {
    const { broker } = await fakeCore(() => ({}))
    broker.connect()
    await waitFor(() => broker.linkState === 'ready')
    vi.useFakeTimers()
    try {
      const probe = broker.request('hosts.test', { token: uuid() })
      const ordinary = broker.request('hosts.list')
      vi.advanceTimersByTime(30_000)
      expect(broker.unreceiptedCount).toBe(1)
      expect(await ordinary).toMatchObject({ ok: false, error: { code: 'no_receipt' } })
      vi.advanceTimersByTime(15_000)
      expect(await probe).toMatchObject({ ok: false, error: { code: 'no_receipt' } })
    } finally {
      vi.useRealTimers()
    }
  })

  it('subscribes exactly once per connection, including after a reconnect', async () => {
    const { broker, subscribes } = await fakeCore(() => ({ event_high: '0', reset_required: false }))
    broker.on('welcome', () => undefined) // a listener on 'welcome' must not add a subscription
    broker.connect()
    broker.startEvents()
    await waitFor(() => subscribes.length === 1)
    ;(broker as unknown as { socket: Socket }).socket.destroy()
    await waitFor(() => broker.linkState === 'reconnecting')
    await waitFor(() => subscribes.length === 2)
    await new Promise((r) => setTimeout(r, 200))
    expect(subscribes).toEqual([1, 2])
  })

  it('reports a reset with the new cursor so the window rebuilds from snapshots', async () => {
    const { broker } = await fakeCore(() => ({ event_high: '42', reset_required: true }))
    const resets: Array<{ event_high: string }> = []
    broker.on('reset', (r: { event_high: string }) => resets.push(r))
    broker.connect()
    broker.startEvents()
    await waitFor(() => resets.length === 1)
    expect(resets[0]).toEqual({ event_high: '42' })
    expect(broker.cursor).toBe('42')
  })
})

describe('fixture core snapshots and command identity', () => {
  async function conversation(broker: Broker): Promise<string> {
    const created = (await broker.request('conversations.create', {})) as { ok: true; result: { conversation: { id: string } } }
    return created.result.conversation.id
  }

  async function submit(broker: Broker, cid: string, text: string): Promise<string> {
    const sub = uuid()
    const sent = (await broker.request('submission.send', { client_submission_id: sub, conversation_id: cid, text }, sub)) as {
      ok: true
      result: { request_id: string }
    }
    return sent.result.request_id
  }

  it('snapshots the running task, queued follow-ups and their controls', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const cid = await conversation(broker)
    const running = await submit(broker, cid, 'slow first')
    await waitFor(() => events.some((e) => e.type === 'request.started'))
    const queued = await submit(broker, cid, 'second')
    await waitFor(() => events.some((e) => e.type === 'request.queued'))
    const steer = uuid()
    await broker.request('control.steer', { control_command_id: steer, conversation_id: cid, request_id: running, generation: 1, text: 'note' }, steer)

    const snap = (await broker.request('conversation.snapshot', { conversation_id: cid })) as { ok: true; result: Record<string, unknown> }
    expect(snap.ok).toBe(true)
    const result = snap.result as {
      watermark: string
      running: { request_id: string; generation: number }
      queued: Array<{ request_id: string }>
      controls: Array<{ control_command_id: string; disposition: string }>
      messages: { items: unknown[] }
    }
    expect(result.running).toMatchObject({ request_id: running, generation: 1 })
    expect(result.queued.map((q) => q.request_id)).toEqual([queued])
    expect(result.controls).toEqual([expect.objectContaining({ control_command_id: steer, disposition: 'queued' })])
    expect(Number(result.watermark)).toBeGreaterThanOrEqual(Math.max(...events.map((e) => e.seq)))
    expect(result.messages.items).toHaveLength(2)

    const stop = uuid()
    await broker.request('control.stop', { control_command_id: stop, conversation_id: cid, request_id: running, generation: 1 }, stop)
  })

  it('withdraws a queued follow-up when it is stopped, so it never starts', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const cid = await conversation(broker)
    const running = await submit(broker, cid, 'slow first')
    await waitFor(() => events.some((e) => e.type === 'request.started'))
    const queued = await submit(broker, cid, 'second')
    const stopQueued = uuid()
    const result = await broker.request('control.stop', { control_command_id: stopQueued, conversation_id: cid, request_id: queued, generation: 1 }, stopQueued)
    expect(result).toMatchObject({ ok: true, result: { disposition: 'requested' } })
    await waitFor(() => events.some((e) => e.type === 'request.cancelled' && e.payload.request_id === queued))
    const receipt = events.find((e) => e.type === 'control.receipt' && e.payload.control_command_id === stopQueued)
    expect(receipt?.payload).toMatchObject({ kind: 'stop', disposition: 'confirmed', request_id: queued, conversation_id: cid })

    const stopRunning = uuid()
    await broker.request('control.stop', { control_command_id: stopRunning, conversation_id: cid, request_id: running, generation: 1 }, stopRunning)
    await waitFor(() => events.some((e) => e.type === 'request.cancelled' && e.payload.request_id === running))
    await new Promise((r) => setTimeout(r, 300))
    expect(events.some((e) => e.type === 'request.started' && e.payload.request_id === queued)).toBe(false)
  })

  it('refuses a command ID reused for a different command, and answers a true repeat with the original result', async () => {
    const core = await withFixture()
    const { broker } = await connectedBroker(core)
    const cid = await conversation(broker)
    const id = uuid()
    const first = await broker.request('submission.send', { client_submission_id: id, conversation_id: cid, text: 'once' }, id)
    expect(first.ok).toBe(true)
    const repeat = await broker.request('submission.send', { client_submission_id: id, conversation_id: cid, text: 'once' }, id)
    expect(repeat).toEqual(first)
    const conflict = await broker.request('conversations.create', { title: 'other' }, id)
    expect(conflict).toMatchObject({ ok: false, error: { code: 'id_conflict' } })
    const listed = (await broker.request('conversations.list')) as { ok: true; result: { items: unknown[] } }
    expect(listed.result.items).toHaveLength(1)
  })
})

describe('subscription answers are stream control', () => {
  const tail = (seq: number) => ({
    t: 'evt',
    seq,
    cursor: String(seq),
    type: 'request.completed',
    entity: { kind: 'request', id: 'r1' },
    at: '2026-10-05T00:00:00Z',
    payload: { conversation_id: 'c1', request_id: 'r1', generation: 1, unknown_effects: 0 }
  })

  /** A fake core whose answer to each subscription is scripted per connection. */
  async function scripted(answer: (socket: Socket, id: unknown, connection: number) => void) {
    const dir = mkdtempSync(join(tmpdir(), 'odin-fake-core-'))
    const socketPath = join(dir, 'core.sock')
    const perConnection: number[] = []
    const sockets: Socket[] = []
    const server: Server = createServer((socket) => {
      sockets.push(socket)
      const connection = perConnection.push(0)
      const decoder = new FrameDecoder()
      socket.on('data', (chunk) => {
        for (const frame of decoder.push(chunk)) {
          if (frame.t === 'hello') {
            socket.write(encodeFrame({ t: 'welcome', protocol: { major: 0, minor: 2 }, core: { instance_id: 'fake', version: '0' }, profile_id: 'default', capabilities: [], features: [], max_frame: 4194304, event_high: '1' }))
          } else if (frame.t === 'req' && frame.method === 'events.subscribe') {
            perConnection[connection - 1]! += 1
            answer(socket, frame.id, connection)
          }
        }
      })
    })
    await new Promise<void>((r) => server.listen(socketPath, () => r()))
    const broker = new Broker({ socketPath, readToken: () => 'x'.repeat(64), profileId: 'default', clientVersion: 'test', requestTimeoutMs: 30, reconnectDelaysMs: [50] })
    const observed: string[] = []
    broker.on('event', (e: CoreEvent) => observed.push(`event:${e.seq}`))
    broker.on('reset', (r: { event_high: string }) => observed.push(`reset:${r.event_high}`))
    broker.on('receipt', () => observed.push('receipt'))
    cleanups.push(() => {
      broker.close()
      for (const s of sockets) s.destroy()
      server.close()
      rmSync(dir, { recursive: true, force: true })
    })
    return { broker, observed, perConnection }
  }

  it('applies a reset that arrives after the subscription timed out, before the event that follows it', async () => {
    const { broker, observed } = await scripted((socket, id) => {
      setTimeout(() => socket.write(encodeFrame({ t: 'res', id, ok: true, result: { event_high: '100', reset_required: true } })), 120)
      setTimeout(() => socket.write(encodeFrame(tail(101))), 140)
    })
    broker.connect()
    broker.startEvents()
    await waitFor(() => observed.includes('event:101'))
    expect(observed).toEqual(['reset:100', 'event:101'])
    expect(broker.cursor).toBe('101')
    expect(broker.unreceiptedCount).toBe(0)
  })

  it('applies a reset coalesced with the first tail event in one write, in order', async () => {
    const { broker, observed } = await scripted((socket, id) => {
      socket.write(Buffer.concat([encodeFrame({ t: 'res', id, ok: true, result: { event_high: '100', reset_required: true } }), encodeFrame(tail(101))]))
    })
    broker.connect()
    broker.startEvents()
    await waitFor(() => observed.includes('event:101'))
    expect(observed).toEqual(['reset:100', 'event:101'])
  })

  it('never re-sends a subscription whose answer was lost: the next connection makes exactly one', async () => {
    const { broker, observed, perConnection } = await scripted((socket, id, connection) => {
      if (connection === 1) setTimeout(() => socket.destroy(), 60) // the answer is lost with the connection
      else socket.write(encodeFrame({ t: 'res', id, ok: true, result: { event_high: '1', reset_required: false } }))
    })
    broker.connect()
    broker.startEvents()
    await waitFor(() => perConnection.length === 2 && perConnection[1] === 1)
    await new Promise((r) => setTimeout(r, 200))
    expect(perConnection).toEqual([1, 1])
    expect(broker.unreceiptedCount).toBe(0)
    expect(observed).not.toContain('receipt')
  })
})

describe('fixture core conversation management (minor 3)', () => {
  type Conv = { id: string; rev: number; unread: number; inherited_from?: { conversation_id: string; message_id: string } | null }
  const result = <T>(settled: Awaited<ReturnType<Broker['request']>>): T => {
    if (!settled.ok) throw new Error(`${settled.error.code}: ${settled.error.message}`)
    return settled.result as T
  }

  async function chatWithReply(broker: Broker, events: CoreEvent[], text: string) {
    const conv = result<{ conversation: Conv }>(await broker.request('conversations.create', {})).conversation
    const sub = uuid()
    await broker.request('submission.send', { client_submission_id: sub, conversation_id: conv.id, text }, sub)
    await waitFor(() => events.some((e) => e.type === 'request.completed'))
    return conv
  }

  it('refuses to delete a conversation while Odin works in it, then deletes it and says so', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const conv = result<{ conversation: Conv }>(await broker.request('conversations.create', {})).conversation
    const sub = uuid()
    const sent = result<{ request_id: string }>(await broker.request('submission.send', { client_submission_id: sub, conversation_id: conv.id, text: 'slow' }, sub))
    await waitFor(() => events.some((e) => e.type === 'request.started'))
    expect(await broker.request('conversations.delete', { id: conv.id, expected_rev: conv.rev })).toMatchObject({ ok: false, error: { code: 'busy' } })
    const stop = uuid()
    await broker.request('control.stop', { control_command_id: stop, conversation_id: conv.id, request_id: sent.request_id, generation: 1 }, stop)
    await waitFor(() => events.some((e) => e.type === 'request.cancelled'))
    expect(await broker.request('conversations.delete', { id: conv.id, expected_rev: conv.rev })).toMatchObject({ ok: true, result: { disposition: 'deleted' } })
    await waitFor(() => events.some((e) => e.type === 'conversation.deleted'))
    expect(result<{ items: unknown[] }>(await broker.request('conversations.list')).items).toHaveLength(0)
  })

  it('resets context with a visible notice, and counts and clears unread replies', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const conv = await chatWithReply(broker, events, 'hello')
    let listed = result<{ items: Conv[] }>(await broker.request('conversations.list')).items[0]!
    expect(listed.unread).toBe(1)
    const messages = result<{ items: Array<{ id: string; role: string }> }>(await broker.request('messages.list', { conversation_id: conv.id }))
    const last = messages.items[messages.items.length - 1]!
    expect(result<{ conversation: Conv }>(await broker.request('conversations.mark_read', { id: conv.id, through_message_id: last.id })).conversation.unread).toBe(0)

    const reset = result<{ conversation: Conv }>(await broker.request('conversations.reset_context', { id: conv.id, expected_rev: listed.rev }))
    expect(reset.conversation.rev).toBe(listed.rev + 1)
    expect(events.some((e) => e.type === 'conversation.context_reset')).toBe(true)
    const after = result<{ items: Array<{ role: string; text: string }> }>(await broker.request('messages.list', { conversation_id: conv.id }))
    expect(after.items[after.items.length - 1]).toMatchObject({ role: 'notice' })
    listed = result<{ items: Conv[] }>(await broker.request('conversations.list')).items[0]!
    expect(listed.unread).toBe(0) // the user's own reset is not something to read
  })

  it('starts a thread from a message, finds text, and opens a window around a hit', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const conv = await chatWithReply(broker, events, 'remember the harbour')
    const page = result<{ items: Array<{ id: string }> }>(await broker.request('messages.list', { conversation_id: conv.id }))
    const first = page.items[0]!
    const thread = result<{ conversation: Conv }>(await broker.request('conversations.create', { parent_id: conv.id, from_message_id: first.id })).conversation
    expect(thread.inherited_from).toMatchObject({ conversation_id: conv.id, message_id: first.id })
    expect(await broker.request('conversations.create', { parent_id: conv.id, from_message_id: 'm_missing' })).toMatchObject({ ok: false, error: { code: 'not_found' } })

    const found = result<{ hits: Array<{ message_id: string; snippet: string }> }>(await broker.request('search.query', { query: 'HARBOUR' }))
    expect(found.hits.length).toBe(2) // the user's message and the echoed reply
    expect(found.hits[0]!.snippet.toLowerCase()).toContain('harbour')
    for (const conversation_ids of [[], [thread.id, 'c_missing']]) {
      expect(result(await broker.request('search.query', { query: 'harbour', conversation_ids })))
        .toMatchObject({ hits: [], next_cursor: null })
    }
    expect(result(await broker.request('search.query', { query: 'harbour', conversation_ids: [conv.id], limit: 1 })))
      .toMatchObject({ hits: [found.hits[0]], next_cursor: '1' })
    expect(await broker.request('search.query', { query: 'harbour', conversation_ids: [0] }))
      .toMatchObject({ ok: false, error: { code: 'bad_request' } })
    expect(await broker.request('search.query', { query: '   ' })).toMatchObject({ ok: false, error: { code: 'bad_request' } })
    // No character cap: a long query is searched, and only a request too big for one frame is refused, by name.
    expect(await broker.request('search.query', { query: 'harbour '.repeat(25_001) })).toMatchObject({ ok: true })
    expect(await broker.request('search.query', { query: 'x'.repeat(5 * 1024 * 1024) })).toMatchObject({
      ok: false,
      error: { code: 'bad_request', message: expect.stringMatching(/exceeds the 4194304-byte limit/) }
    })
    const around = result<{ items: Array<{ id: string }>; has_before: boolean; has_after: boolean }>(
      await broker.request('messages.around', { conversation_id: conv.id, message_id: first.id, before: 0, after: 0 })
    )
    expect(around.items.map((m) => m.id)).toEqual([first.id])
    expect(around).toMatchObject({ has_before: false, has_after: true })
  })

  it('rejects a missing transcript paging anchor instead of returning the newest page', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const conv = await chatWithReply(broker, events, 'one page of history')
    expect(await broker.request('messages.list', { conversation_id: conv.id, before: 'm_missing' }))
      .toMatchObject({ ok: false, error: { code: 'not_found' } })
  })

  it('allows context reset while a fixture request is running', async () => {
    const core = await withFixture()
    const { broker, events } = await connectedBroker(core)
    const conv = result<{ conversation: Conv }>(await broker.request('conversations.create', {})).conversation
    const sub = uuid()
    const sent = result<{ request_id: string }>(await broker.request('submission.send', { client_submission_id: sub, conversation_id: conv.id, text: 'slow' }, sub))
    await waitFor(() => events.some((e) => e.type === 'request.started'))
    expect(await broker.request('conversations.delete', { id: conv.id, expected_rev: conv.rev }))
      .toMatchObject({ ok: false, error: { code: 'busy' } })
    const reset = await broker.request('conversations.reset_context', { id: conv.id, expected_rev: conv.rev })
    expect(reset.ok).toBe(true)
    expect(events.some((e) => e.type === 'conversation.context_reset')).toBe(true)
    const stop = uuid()
    await broker.request('control.stop', { control_command_id: stop, conversation_id: conv.id, request_id: sent.request_id, generation: 1 }, stop)
    await waitFor(() => events.some((e) => e.type === 'request.cancelled'))
  })
})
