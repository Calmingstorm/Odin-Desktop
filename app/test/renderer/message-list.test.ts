// The message list's scrolling, mounted with its real code and the real store over a fake bridge.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { toRaw } from 'vue'
import type { Conversation, ConversationSnapshot, CoreEvent, Message, Result } from '../../src/shared/api'
import { flush, heldFrames, mount, type Host, type Mounted } from './component-host'

vi.mock('../../src/renderer/src/components/Message.vue', async () => {
  const { h } = await import('vue')
  return { default: { props: ['message'], render: (self: { message: Message }) => h('article', self.message.text) } }
})
vi.mock('../../src/renderer/src/components/ResumeBanner.vue', () => ({ default: { render: () => null } }))
vi.mock('../../src/renderer/src/components/ToolActivity.vue', async () => {
  const { h } = await import('vue')
  return { default: { props: ['entries', 'requestId'], render: (self: { entries: unknown[]; requestId: string }) =>
    h('aside', { 'data-request': self.requestId }, `${self.entries.length} receipts`) } }
})

type Store = typeof import('../../src/renderer/src/store')

function conversation(id: string): Conversation {
  return { id, title: id, rev: 1, parent_id: null, updated_at: '2026-10-05T00:00:00Z', unread: 0, archived: false }
}

function message(id: string): Message {
  return { id, role: 'assistant', text: id, created_at: '2026-10-05T00:00:00Z' }
}

function snapshot(id: string): Result<ConversationSnapshot> {
  return {
    ok: true,
    result: {
      conversation: conversation(id),
      watermark: '1',
      messages: { items: Array.from({ length: 50 }, (_, i) => message(`${id}-${i}`)), has_more: false },
      running: null,
      queued: [],
      recent: [],
      unresolved: [],
      tools: {},
      controls: []
    }
  }
}

let store: Store
let mounted: Mounted
let scroller: Host
let frames: ReturnType<typeof heldFrames>
/** Snapshots held back by conversation, until the test releases them. */
let held: Map<string, (answer: Result<ConversationSnapshot>) => void>
let deliverEvent: (event: CoreEvent) => void
let resize: () => void
let observed: unknown[]
let disconnected: ReturnType<typeof vi.fn>

const HIT_TOP = 150

beforeEach(async () => {
  vi.resetModules()
  observed = []
  disconnected = vi.fn()
  vi.stubGlobal('ResizeObserver', class {
    constructor(callback: () => void) { resize = callback }
    observe(target: unknown) { observed.push(toRaw(target)) }
    disconnect = disconnected
  })
  held = new Map()
  const api = {
    getAppState: async () => ({ link: 'ready', coreInstanceId: 'core-1', noTray: false, unreceipted: 0 }),
    getSettings: async () => ({ ok: true, result: { autostart: false, notifications: { enabled: true } } }),
    listConversations: async () => ({
      ok: true,
      result: { items: ['c1', 'c2'].map((id) => ({ ...conversation(id), activity: { running: null, queued: [] } })), watermark: '1' }
    }),
    getDraft: async () => ({ ok: true, result: { text: '' } }),
    snapshotConversation: (params: { conversation_id: string }) =>
      params.conversation_id === 'c2' && held.has('hold-c2')
        ? new Promise((resolve) => held.set('c2', resolve))
        : Promise.resolve(snapshot(params.conversation_id)),
    messagesAround: async () => ({ ok: true, result: { items: [message('old')], has_before: true, has_after: true } }),
    markRead: async (params: { id: string }) => ({ ok: true, result: { conversation: conversation(params.id) } }),
    onEvent: (listener: (event: CoreEvent) => void) => { deliverEvent = listener; return () => undefined },
    onAppState: () => () => undefined,
    onReceipt: () => () => undefined,
    onReset: () => () => undefined,
    onOpenConversation: () => () => undefined
  }
  ;(globalThis as unknown as { window: unknown }).window = { odin: api, addEventListener: () => undefined }
  store = await import('../../src/renderer/src/store')
  // A search result's message sits HIT_TOP down the list: scrolling it into view puts it there.
  ;(globalThis as unknown as { document: unknown }).document = {
    visibilityState: 'hidden',
    hasFocus: () => false,
    addEventListener: () => undefined,
    activeElement: null,
    getElementById: () => ({ scrollIntoView: () => (scroller.scrollTop = HIT_TOP) })
  }
  frames = heldFrames()
  await store.init()
  const MessageList = (await import('../../src/renderer/src/components/MessageList.vue')).default
  mounted = mount(MessageList)
  scroller = mounted.root.find('section')!
  scroller.scrollHeight = 5000
  scroller.clientHeight = 500
  await flush()
})

afterEach(() => { mounted.unmount(); vi.unstubAllGlobals() })

/** Delivers frames until the scroll in progress, if any, is done. */
async function settle(): Promise<void> {
  for (let i = 0; i < 70 && frames.pending(); i++) await frames.deliver()
  expect(frames.pending()).toBe(0)
}

async function searchHit(conversationId: string): Promise<void> {
  await store.jumpTo({ conversation_id: conversationId, message_id: 'old', role: 'assistant', snippet: '', created_at: '' })
  await flush()
}

describe('scrolling to the latest messages', () => {
  it('lets even a short trackpad gesture win over resize before and after the first scroll event', async () => {
    await settle()
    scroller.scrollTop = 4500
    scroller.fire('wheelPassive', { deltaY: -9 })
    const writes = scroller.scrolls.length
    scroller.scrollHeight += 15; resize(); await flush(); await settle()
    expect(scroller.scrolls.length).toBe(writes)
    scroller.scrollTop = 4491; scroller.fire('scrollPassive')
    scroller.scrollHeight += 500; resize(); await flush(); await settle()
    expect(scroller.scrollTop).toBe(4491)
    scroller.fire('wheelPassive', { deltaY: 550 })
    scroller.scrollTop = 5015; scroller.fire('scrollPassive')
    scroller.scrollHeight += 20; resize(); await flush(); await settle()
    expect(scroller.scrollTop).toBe(5035)
  })

  it('does not rewrite a settled position during resize and frame checks', async () => {
    await settle()
    scroller.scrollTop = 4500
    const writes = scroller.scrolls.length
    resize(); await flush(); await settle()
    expect(scroller.scrolls.length).toBe(writes)
    scroller.scrollHeight += 42; resize(); await flush(); await settle()
    expect(scroller.scrolls.slice(writes)).toEqual([4542])
  })

  it('holds the opening of a disclosure rather than chasing the end of long tool output', async () => {
    await settle()
    scroller.scrollTop = 4500
    scroller.fire('clickCapture', { target: { closest: () => ({}) } })
    scroller.scrollHeight = 6200; resize(); await flush(); await settle()
    scroller.scrollHeight = 8500; resize(); await flush(); await settle()
    expect(scroller.scrollTop).toBe(4500)
  })

  it('keeps reader keyboard navigation unpinned while unrelated keys do not cancel following', async () => {
    await settle()
    scroller.fire('keydown', { key: 'Shift' })
    scroller.scrollHeight = 8000; resize(); await flush(); await settle()
    expect(scroller.scrollTop).toBe(7500)
    scroller.fire('keydown', { key: 'PageUp' })
    scroller.scrollTop = 2000; scroller.fire('scrollPassive')
    scroller.scrollHeight = 10000; resize(); await flush(); await settle()
    expect(scroller.scrollTop).toBe(2000)
  })

  it.each(['wheelPassive', 'pointerdown'])('keeps following after %s at the bottom without a scroll event', async (input) => {
    await settle()
    scroller.fire(input, { deltaY: 120 })
    // A downward wheel at the boundary or a Copy click produces no scroll event.
    scroller.scrollHeight = 8000
    resize()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(7500)
  })

  it.each([null, 'c1-0'])('preserves the reading anchor when older messages load with highlight %s', async highlight => {
    store.state.highlightId = highlight
    await flush()
    await settle()
    let land!: (answer: Result<{ items: Message[]; has_more: boolean }>) => void
    const listMessages = vi.fn(() => new Promise<Result<{ items: Message[]; has_more: boolean }>>((resolve) => { land = resolve }))
    Object.assign(window.odin, { listMessages })
    store.state.views.c1!.hasMore = true; await flush()
    scroller.fire('pointerdown'); scroller.scrollTop = 900; scroller.fire('scrollPassive')
    const button = mounted.root.named('Load older messages')
    const loading = button.fire('click'); await flush()
    expect(mounted.root.named('Loading… older messages').props['aria-disabled']).toBe(true)
    button.fire('click'); await flush()
    expect(listMessages).toHaveBeenCalledExactlyOnceWith({ conversation_id: 'c1', before: 'c1-0', limit: 100 })
    scroller.scrollHeight = 6500
    land({ ok: true, result: { items: [message('earlier')], has_more: false } })
    await loading; await flush(); await settle()
    expect(scroller.scrollTop).toBe(2400)
    expect(store.state.views.c1!.messages[0]!.id).toBe('earlier')
    const exhausted = mounted.root.named('All older messages loaded')
    expect(exhausted.props['aria-disabled']).toBe(true)
    exhausted.fire('click'); await flush()
    expect(listMessages).toHaveBeenCalledTimes(1)
  })

  it('does not rewind a reader who moved while a history page was in flight', async () => {
    await settle()
    let land!: (answer: Result<{ items: Message[]; has_more: boolean }>) => void
    Object.assign(window.odin, { listMessages: () => new Promise(resolve => { land = resolve }) })
    store.state.views.c1!.hasMore = true; await flush()
    scroller.scrollTop = 0
    let top = 72
    Object.assign(scroller, { getBoundingClientRect: () => ({ top: 0 }) })
    const content = mounted.root.findAll(n => n.props.class === 'message-content')[0]!
    Object.assign(content, { querySelector: () => ({ isConnected: true, getBoundingClientRect: () => ({ top: top - scroller.scrollTop }) }) })
    const loading = mounted.root.named('Load older messages').fire('click'); await flush()
    scroller.scrollTop = 180
    top += 750
    scroller.scrollHeight += 1000 // 750 prepended, 250 appended
    land({ ok: true, result: { items: [message('earlier')], has_more: false } })
    await loading; await flush(); await settle()
    expect(scroller.scrollTop).toBe(930)
  })

  it('shows local unknown receipts, detailed active steers, unresolved effects and queued follow-ups', async () => {
    const view = store.state.views.c1!
    view.running = { request_id: 'active', generation: 1, started_at: '2026-10-05T00:00:00Z' }
    view.queued = [{ request_id: 'follow-up', generation: 1, message_id: 'follow-up-message' }]
    view.unresolved = [{ request_id: 'uncertain', generation: 1, at: '2026-10-05T00:00:00Z', outcome: 'failed', unknown_effects: 2 }]
    store.state.pending.push({ client_submission_id: 'pending', conversation_id: 'c1', text: 'Uncertain submission', status: 'unknown' })
    for (const status of ['consumed', 'queued', 'unknown'] as const) store.state.controls.push({ control_command_id: status, kind: 'steer', conversation_id: 'c1', request_id: 'active', generation: 1, status, text: `Steer ${status}`, detail: 'Receipt detail' })
    store.state.controls.push({ control_command_id: 'active-stop', kind: 'stop', conversation_id: 'c1', request_id: 'active', generation: 1, status: 'unknown' })
    await flush()
    expect(mounted.root.textContent()).toContain('1 follow-up queued')
    expect(mounted.root.textContent()).not.toContain('Added to Odin’s context')
    expect(mounted.root.textContent()).toContain('Steer consumed')
    expect(mounted.root.textContent()).toContain('waiting for Odin to read it: Receipt detail')
    const { activePersonality } = await import('../../src/renderer/src/assistant-name')
    activePersonality.value = { preset: 'custom', custom_name: 'Freya', presets: {} } as NonNullable<typeof activePersonality.value>
    await flush()
    expect(mounted.root.textContent()).toContain('waiting for Freya to read it: Receipt detail')
    const pending = mounted.root.findAll(node => String(node.props.class).includes('awaiting-steer'))
    expect(pending).toHaveLength(1)
    expect(pending[0]!.textContent()).toContain('Steer queued')
    expect(mounted.root.findAll(node => node.props.class === 'orbit')).toHaveLength(1)
    expect(mounted.root.textContent()).toContain('outcome unknown; it will not be sent again: Receipt detail')
    const review = scroller.find('details')!
    expect(review.props.open).toBeFalsy()
    expect(review.find('summary')?.textContent()).toBe('Earlier work · 2 unconfirmed actions')
    expect(review.find('p')?.textContent()).toContain('These actions won’t repeat automatically. Check before trying again.')
    expect(mounted.root.findAll((node) => node.props['aria-label'] === 'Control receipts')[0]!.textContent()).toContain('Stopoutcome unknown; it will not be sent again')
    await settle()
  })

  it('observes inner content and follows late image/file layout after initial scrolling settles', async () => {
    await settle()
    expect(observed).toContain(scroller)
    expect(observed).toContain(mounted.root.findAll((n) => n.props.class === 'message-content')[0])
    for (const growth of [8000, 12000]) {
      scroller.scrollHeight = growth
      resize()
      await flush()
      await settle()
      expect(scroller.scrollTop).toBe(growth - 500)
      scroller.fire('scrollPassive')
    }
  })

  it('never follows late growth after reader scroll-up, even during an active end scroll', async () => {
    await settle()
    await store.openLatest('c1')
    await flush()
    scroller.fire('wheelPassive', { deltaY: -100 })
    scroller.scrollTop = 1000
    scroller.fire('scrollPassive')
    const before = scroller.scrolls.length
    scroller.scrollHeight = 12000
    resize()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(1000)
    expect(scroller.scrolls.length).toBe(before)
  })

  it('pins again when the reader scrolls back to the end', async () => {
    await settle()
    scroller.fire('wheelPassive', { deltaY: -100 })
    scroller.scrollTop = 1000
    scroller.fire('scrollPassive')
    scroller.scrollTop = 4500
    scroller.fire('scrollPassive')
    scroller.scrollHeight = 8000
    resize()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(7500)
  })

  it('does not repin a highlighted search result when images grow', async () => {
    await settle()
    await searchHit('c1')
    await settle()
    scroller.scrollHeight = 9000
    resize()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(HIT_TOP)
  })

  it('preserves follow intent when End is pressed at the already settled bottom', async () => {
    await settle()
    scroller.fire('keydown', { key: 'End', ctrlKey: true })
    await flush()
    await settle()
    scroller.scrollHeight = 8000
    resize()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(7500)
  })

  it('ignores browser layout scroll events while pinned, before a content observer fires', async () => {
    await settle()
    scroller.scrollHeight = 8000
    scroller.scrollTop = 4600
    scroller.fire('scrollPassive')
    resize()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(7500)
  })

  it('retains tool-publication authors through history snapshots and committed frames', async () => {
    const artifact = { ref: 'image', name: 'Image', mime: 'image/png', size: 10, kind: 'image' as const, available: true }
    const first: Message = { ...message('authored-history'), role: 'notice', author: 'odin', request_id: 'r1', artifacts: [artifact] }
    const answer = snapshot('c2')
    if (!answer.ok) throw new Error('fixture snapshot must succeed')
    answer.result.messages.items = [first]
    held.set('hold-c2', () => undefined)
    const opening = store.select('c2')
    await flush()
    held.get('c2')!(answer)
    await opening
    await flush()
    expect(store.state.views.c2!.messages[0]).toEqual(first)
    const second: Message = { ...first, id: 'authored-live', request_id: 'r2' }
    deliverEvent({ seq: 3, cursor: '3', type: 'message.committed', entity: { kind: 'message', id: second.id },
      at: second.created_at, payload: { conversation_id: 'c2', message: second } })
    await flush()
    expect(store.state.views.c2!.messages.at(-1)).toEqual(second)
    await settle()
  })

  it('starts following the new conversation after leaving a scrolled-up conversation', async () => {
    await settle()
    scroller.scrollTop = 1000
    scroller.fire('scrollPassive')
    await store.select('c2')
    await flush()
    await settle()
    scroller.scrollHeight = 9000
    resize()
    await flush()
    await settle()
    expect(store.state.activeId).toBe('c2')
    expect(scroller.scrollTop).toBe(8500)
  })

  it('keeps following with history focused after the reader returns to the end', async () => {
    await settle()
    const doc = document as unknown as { activeElement: unknown }
    doc.activeElement = scroller
    Object.assign(scroller, { contains: (element: unknown) => element === scroller })
    scroller.fire('pointerdown')
    scroller.scrollTop = 4400
    scroller.fire('scrollPassive')
    scroller.scrollTop = 4500
    scroller.fire('scrollPassive')
    scroller.scrollHeight = 8000
    resize()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(7500)
  })

  it('places admitted steers in event order, interleaves hidden updates and restores the same sequence after a snapshot', async () => {
    const { chatTimeline } = await import('../../src/renderer/src/chat-timeline')
    const view = store.state.views.c1!
    view.messages = []
    const at = '2026-10-05T00:00:00Z'
    const emit = (seq: number, type: string, extra = {}) => store.applyEvent({ seq, cursor: String(seq), type, at,
      entity: { kind: 'request', id: 'r' }, payload: { conversation_id: 'c1', request_id: 'r', generation: 1, ...extra } })
    const call = (id: string) => ({ invocation_id: id, tool: 'run_command', summary: 'Run checks' })
    const steer = { kind: 'steer', control_command_id: 's' }
    emit(2, 'request.started')
    emit(3, 'tool.started', call('one'))
    emit(4, 'message.committed', { message: { ...message('update'), role: 'update', request_id: 'r' } })
    emit(5, 'tool.started', call('two'))
    emit(6, 'control.receipt', { ...steer, disposition: 'queued', text: 'Also check backups' })
    emit(7, 'tool.started', call('three'))
    emit(8, 'control.receipt', { ...steer, disposition: 'consumed' })
    emit(9, 'tool.settled', { invocation_id: 'one', outcome: 'success' })
    await flush()
    expect(mounted.root.textContent()).toContain('2 receipts')
    expect(mounted.root.textContent()).toContain('Also check backups')
    expect(mounted.root.textContent()).not.toContain('update')
    emit(10, 'message.committed', { message: { ...message('answer'), request_id: 'r' } })
    emit(11, 'request.completed')
    await flush()
    const rendered = mounted.root.textContent()
    expect(rendered).toMatch(/2 receipts.*Also check backups.*1 receipts.*answer/)
    expect(rendered.match(/Also check backups/g)).toHaveLength(1)
    const rows = chatTimeline(view.messages, { activity: view.activity, tools: view.tools })
    expect(rows.map((r) => r.kind === 'activity' ? r.items.map((item) => item.kind === 'call' ? item.call.invocation_id : item.message.id) : r.kind))
      .toEqual([['one', 'update', 'two'], 'steer', ['three'], 'message'])
    await settle()
  })

  it('shows Stop only for the live generation without adding a read receipt under a consumed steer', async () => {
    const view = store.state.views.c1!
    view.running = { request_id: 'ended', generation: 1, started_at: '2026-10-05T00:00:00Z' }
    view.controls.stop = { control_command_id: 'stop', kind: 'stop', request_id: 'ended', generation: 1, status: 'confirmed' }
    view.controls.steer = { control_command_id: 'steer', kind: 'steer', request_id: 'ended', generation: 1, status: 'consumed' }
    store.state.controls.push({ control_command_id: 'wrong-generation', kind: 'stop', conversation_id: 'c1', request_id: 'ended', generation: 2, status: 'unknown' })
    await flush()
    expect(mounted.root.textContent()).toContain('confirmed by Odin')
    expect(mounted.root.textContent()).not.toContain('Added to Odin’s context')
    expect(mounted.root.textContent()).not.toContain('outcome unknown; it will not be sent again')
    view.running = null
    await flush()
    expect(mounted.root.textContent()).not.toContain('confirmed by Odin')
    expect(mounted.root.textContent()).not.toContain('Added to Odin’s context')
    // Local command history is retained for late receipts/idempotency, but not displayed as chat history.
    expect(store.state.controls).toHaveLength(1)
    await settle()
  })

  it('does not resurrect local controls when a fresh snapshot has no running task or controls', async () => {
    store.state.controls.push({ control_command_id: 'local-stop', kind: 'stop', conversation_id: 'c1', request_id: 'ended', generation: 1, status: 'confirmed' },
      { control_command_id: 'local-steer', kind: 'steer', conversation_id: 'c1', request_id: 'ended', generation: 1, status: 'consumed' })
    await store.openLatest('c1'); await flush()
    expect(store.state.views.c1!.controls).toEqual({})
    expect(mounted.root.textContent()).not.toContain('confirmed by Odin')
    expect(mounted.root.textContent()).not.toContain('Added to Odin’s context')
    await settle()
  })

  it('keeps a bare stopped outcome until that request gets an assistant reply, not an unrelated reply or notice', async () => {
    const view = store.state.views.c1!
    view.recent.push({ request_id: 'stopped', generation: 1, outcome: 'cancelled', unknown_effects: 0, at: '2026-10-05T00:00:00Z' })
    view.messages.push({ ...message('notice'), role: 'notice', request_id: 'stopped' })
    await flush()
    expect(mounted.root.textContent()).toContain('The task was stopped.')
    view.messages.push({ ...message('reply'), request_id: 'stopped', text: 'Task stopped by user. The current step completed.' })
    await flush()
    expect(mounted.root.textContent()).not.toContain('The task was stopped.')
    expect(mounted.root.textContent()).toContain('Task stopped by user.')
    await settle()
  })

  it('keeps unresolved effects visible while dismissing and waiting for a late confirmation', async () => {
    const view = store.state.views.c1!
    view.unresolved = [{ request_id: 'unknown', generation: 1, outcome: 'failed', unknown_effects: 1, at: '2026-10-05T00:00:00Z' }]
    let answer!: (value: unknown) => void
    const acknowledgeEffects = vi.fn(() => new Promise((resolve) => { answer = resolve }))
    Object.assign(window.odin, { acknowledgeEffects })
    await flush()
    expect(scroller.find('summary')?.textContent()).toContain('1 unconfirmed action')
    expect(scroller.find('details')?.props.open).toBeFalsy()
    expect(scroller.textContent()).toContain('Changes may already have happened')
    const pending = mounted.root.button('Dismiss').fire('click')
    await flush()
    expect(mounted.root.button('Dismissing…').props.disabled).toBe(true)
    expect(view.unresolved).toHaveLength(1)
    answer({ ok: false, error: { code: 'no_receipt', message: 'No receipt yet.', disposition: 'outcome_unknown' } })
    await pending; await flush()
    expect(mounted.root.button('Waiting for confirmation').props.disabled).toBe(true)
    expect(view.unresolved).toHaveLength(1)
    expect(acknowledgeEffects).toHaveBeenCalledTimes(1)
    store.applyEvent({ seq: 2, cursor: '2', type: 'effects.resolved', entity: { kind: 'request', id: 'unknown' },
      at: '2026-10-05T00:00:00Z', payload: { conversation_id: 'c1', request_id: 'unknown', generation: 1, remaining: 0 } })
    await flush()
    expect(scroller.find('details')).toBeUndefined()
  })
  it('counts down only the live request generation, speaks once and restores normal work at the deadline', async () => {
    vi.useFakeTimers()
    try {
      const now = Date.now() / 1000
      const frame = (seq: number, retry_at: number | null, generation = 2, request_id = 'r') => deliverEvent({
        type: 'request.throttle', seq, cursor: String(seq), at: new Date().toISOString(), entity: { kind: 'request', id: request_id },
        payload: { conversation_id: 'c1', request_id, generation, retry_at }
      })
      const view = store.state.views.c1!
      view.running = { request_id: 'r', generation: 2, started_at: new Date().toISOString() }
      view.queued = [{ request_id: 'next', generation: 1, message_id: 'q' }]
      await flush()
      frame(2, now + 11.5)
      await flush()
      const line = scroller.findAll((node) => node.props.class === 'working-line')[0]!
      const timer = line.findAll((node) => node.props.role === 'timer')[0]!
      const speech = mounted.root.findAll((node) => node.props.class === 'chat-announcement')[0]!
      expect(timer.props['aria-live']).toBe('off')
      expect(timer.textContent()).toBe('OpenAI is busy. Trying again in 12 seconds.')
      expect(speech.textContent()).toBe(timer.textContent())
      expect(line.textContent()).toContain('1 follow-up queued')
      expect(line.textContent()).not.toContain('is working')
      frame(3, null, 1)
      frame(4, now + 88, 2, 'other')
      frame(2, null)
      await vi.advanceTimersByTimeAsync(10500)
      expect(timer.textContent()).toContain('in 1 second.')
      expect(speech.textContent()).toContain('in 12 seconds.')
      await vi.advanceTimersByTimeAsync(1000)
      expect(line.textContent()).toContain('Odin is working…')
      expect(speech.textContent()).toBe('Odin is working.')
      expect(vi.getTimerCount()).toBe(0)
      frame(5, now + 50)
      await flush()
      expect(line.textContent()).toContain('OpenAI is busy')
      frame(6, null)
      await flush()
      expect(line.textContent()).not.toContain('OpenAI is busy')
      expect(vi.getTimerCount()).toBe(0)
    } finally { vi.useRealTimers() }
  })

  it('restores a live wait from a chat snapshot and sends Stop without waiting for the next tick', async () => {
    vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] }) // keep the scroll fixture's held frames
    try {
      const stop = vi.fn(async () => ({ ok: true, result: { disposition: 'requested' } }))
      Object.assign(window.odin, { stop })
      const answer = snapshot('c2')
      if (!answer.ok) throw new Error('fixture snapshot must succeed')
      answer.result.running = { request_id: 'r', generation: 3, started_at: new Date().toISOString(), retry_at: Date.now() / 1000 + 20 }
      held.set('hold-c2', () => undefined)
      const opening = store.select('c2')
      await flush()
      await vi.advanceTimersByTimeAsync(3000)
      held.get('c2')!(answer)
      await opening
      await flush()
      expect(scroller.textContent()).toContain('Trying again in 17 seconds.')
      await store.stop()
      await flush()
      expect(stop).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ request_id: 'r', generation: 3, conversation_id: 'c2' }))
      expect(scroller.textContent()).toContain('Stopping…')
      expect(scroller.textContent()).not.toContain('OpenAI is busy')
      expect(vi.getTimerCount()).toBe(0)
    } finally { vi.useRealTimers() }
  })

  it('ticks the stopping working line from tool.started and falls back when the tool settles', async () => {
    vi.useFakeTimers()
    try {
      vi.setSystemTime(new Date('2026-10-05T00:01:10Z'))
      const view = store.state.views.c1!
      view.running = { request_id: 'stopping-task', generation: 3, started_at: '2026-10-04T00:00:00Z' }
      store.state.controls.push({ control_command_id: 'stop', conversation_id: 'c1', kind: 'stop', request_id: 'stopping-task', generation: 3, status: 'requested' })
      store.applyEvent({ seq: 2, cursor: '2', type: 'tool.started', entity: { kind: 'request', id: 'stopping-task' }, at: '2026-10-05T00:00:00Z',
        payload: { conversation_id: 'c1', request_id: 'stopping-task', generation: 3, invocation_id: 'call', tool: 'run_command', summary: 'run_command' } })
      await flush()
      expect(mounted.root.textContent()).toContain('Stopping… waiting for run_command to finish (1:10)')
      await vi.advanceTimersByTimeAsync(1000); await flush()
      expect(mounted.root.textContent()).toContain('Stopping… waiting for run_command to finish (1:11)')
      store.applyEvent({ seq: 3, cursor: '3', type: 'tool.settled', entity: { kind: 'request', id: 'stopping-task' }, at: '2026-10-05T00:01:11Z',
        payload: { conversation_id: 'c1', request_id: 'stopping-task', generation: 3, invocation_id: 'call', outcome: 'success' } })
      await flush()
      const line = mounted.root.findAll((node) => node.props.class === 'working-line')[0]!
      expect(line.textContent()).toBe('Stopping…')
      expect(vi.getTimerCount()).toBe(0)
    } finally { vi.useRealTimers() }
    await settle()
  })

  it('keeps tool receipts after failure without inventing an assistant reply', async () => {
    const view = store.state.views.c1!
    view.running = { request_id: 'failed-task', generation: 1, started_at: '2026-10-05T00:00:00Z' }
    view.tools['failed-task'] = [{ invocation_id: 'actual-call', tool: 'run_command', summary: 'run_command', outcome: 'failure' }]
    await flush()
    expect(mounted.root.findAll((h) => h.tag === 'aside' && h.props['data-request'] === 'failed-task')).toHaveLength(1)
    store.applyEvent({ seq: 2, cursor: '2', type: 'request.failed', entity: { kind: 'request', id: 'failed-task' },
      at: '2026-10-05T00:00:00Z', payload: { conversation_id: 'c1', request_id: 'failed-task', generation: 1, unknown_effects: 0 } })
    await flush()
    expect(mounted.root.findAll((h) => h.tag === 'aside' && h.props['data-request'] === 'failed-task')).toHaveLength(1)
    expect(view.messages.some((m) => m.request_id === 'failed-task' && m.role === 'assistant')).toBe(false)
    expect(mounted.root.textContent()).toContain('The task failed.')
    await settle()
  })
  it('follows the end while it moves, and stops once it holds still', async () => {
    await settle()
    await store.openLatest('c1')
    await flush()
    for (const height of [8000, 11000, 15000]) {
      scroller.scrollHeight = height
      await frames.deliver()
    }
    await settle()
    expect(scroller.scrollTop).toBe(14500)
  })

  it('goes back to the end from a search window', async () => {
    await settle()
    await searchHit('c1')
    expect(scroller.scrollTop).toBe(HIT_TOP)
    store.backToLatest()
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(4500)
  })
})

describe('review round 4: a newer navigation owns the view', () => {
  it('keeps a search result in view when it lands during a scroll to the end (11.R4.1)', async () => {
    await settle()
    await store.openLatest('c1')
    await flush()
    expect(frames.pending()).toBe(1) // the scroll to the end waits for its next frame
    await searchHit('c1')
    expect(store.state.highlightId).toBe('old')
    expect(scroller.scrollTop).toBe(HIT_TOP)
    await settle()
    expect(scroller.scrollTop).toBe(HIT_TOP)
  })

  it("doesn't scroll a conversation the user moved on to when a late notification lands (11.R4.2)", async () => {
    await settle()
    held.set('hold-c2', () => undefined)
    const opening = store.openLatest('c2')
    await flush()
    await settle()
    await store.select('c1')
    await flush()
    await settle()
    await searchHit('c1')
    expect(scroller.scrollTop).toBe(HIT_TOP)
    held.get('c2')!(snapshot('c2'))
    await opening
    await flush()
    await settle()
    expect(store.state.activeId).toBe('c1')
    expect(store.state.highlightId).toBe('old')
    expect(scroller.scrollTop).toBe(HIT_TOP)
  })

  it('stops scrolling when the list goes away', async () => {
    await settle()
    await store.openLatest('c1')
    await flush()
    mounted.unmount()
    expect(disconnected).toHaveBeenCalledOnce()
    const before = scroller.scrolls.length
    scroller.scrollHeight = 9000
    await settle()
    expect(scroller.scrolls.length).toBe(before)
    mounted = mount({ render: () => null }) // afterEach unmounts whatever is mounted
  })
})

describe('accessibility: stable, quiet history', () => {
  it('does not render unpublished assistant drafts; only message.committed enters the history', async () => {
    const rejected = 'REJECTED-ASSISTANT-DRAFT-SECRET'
    const base = { entity: { kind: 'conversation', id: 'c1' }, at: '2026-10-05T00:00:00Z' }
    deliverEvent({ ...base, seq: 2, cursor: '2', type: 'reply.draft', payload: { conversation_id: 'c1', text: rejected } })
    await flush()
    expect(mounted.root.textContent()).not.toContain(rejected)
    const committed = { ...message('accepted'), text: 'Accepted finished reply.' }
    deliverEvent({ ...base, seq: 3, cursor: '3', type: 'message.committed', payload: { conversation_id: 'c1', message: committed } })
    await flush()
    expect(mounted.root.textContent()).toContain(committed.text)
    expect(mounted.root.textContent()).not.toContain(rejected)
  })
  it('does not pull a reader away from older messages when committed history grows', async () => {
    await settle()
    scroller.scrollTop = 1000
    const before = scroller.scrolls.length
    store.state.views.c1!.messages.push(message('new-committed'))
    await flush()
    await settle()
    expect(scroller.scrollTop).toBe(1000)
    expect(scroller.scrolls.length).toBe(before)
  })

  it('keeps the history region and committed messages mounted during recovery', async () => {
    await settle()
    const articles = mounted.root.findAll((h) => h.tag === 'article')
    store.state.loaded = false
    store.state.views.c1!.status = 'loading'
    await flush()
    expect(mounted.root.find('section')).toBe(scroller)
    expect(scroller.props.id).toBe('conversation-history')
    expect(scroller.props.tabindex).toBe('0')
    expect(scroller.props['aria-label']).toBe('Conversation history')
    expect(mounted.root.findAll((h) => h.tag === 'article')).toEqual(articles)
    expect(mounted.root.textContent()).toContain('displayed history remains available')
  })

  it('has no live transcript region and announces only structural state', async () => {
    expect(scroller.props['aria-live']).toBeUndefined()
    const status = mounted.root.findAll((h) => h.props.class === 'chat-announcement')[0]!
    store.state.views.c1!.running = { request_id: 'r', generation: 1, started_at: '2026-10-05T00:00:00Z' }
    await flush()
    expect(status.textContent()).toBe('Odin is working.')
    store.state.views.c1!.messages.push({ ...message('committed'), text: 'COMMITTED-REPLY' })
    await flush()
    expect(status.textContent()).not.toContain('COMMITTED-REPLY')
  })
})

describe('a jumped-to message taller than the view', () => {
  it('opens at its start, where reading begins; a shorter one stays centred', async () => {
    await settle()
    const doc = (globalThis as unknown as { document: { getElementById: unknown } }).document
    const original = doc.getElementById
    const placements: unknown[] = []
    try {
      for (const offsetHeight of [2000, 120]) {
        doc.getElementById = () => ({ offsetHeight, scrollIntoView: (options: unknown) => placements.push(options) })
        store.state.highlightId = null
        await flush()
        await searchHit('c1')
        await settle()
      }
    } finally {
      doc.getElementById = original
    }
    // The view is 500 px high: 2,000 px opens at the start, 120 px is centred.
    expect(placements).toEqual([{ block: 'start' }, { block: 'center' }])
  })
})

describe('a jumped-to message that has never rendered here (review #87)', () => {
  /** A target known only by its 120 px estimate until it renders at 3,000 px. */
  function unrendered(placements: unknown[]) {
    const target = { isConnected: true, height: 120, get offsetHeight() { return this.height },
      scrollIntoView: (options: unknown) => placements.push(options) }
    return target
  }

  it('moves to its start once it renders taller than the view', async () => {
    await settle()
    const doc = (globalThis as unknown as { document: { getElementById: unknown } }).document
    const original = doc.getElementById
    const placements: unknown[] = []
    const target = unrendered(placements)
    try {
      doc.getElementById = () => target
      await searchHit('c1')
      expect(placements).toEqual([{ block: 'center' }]) // only the estimate is known yet
      target.height = 3000 // brought into view, it renders at its real size
      await settle()
    } finally {
      doc.getElementById = original
    }
    expect(placements).toEqual([{ block: 'center' }, { block: 'start' }])
  })

  it('does not mistake programmatic scroll events between highlight frames for reader input', async () => {
    await settle()
    const doc = document as unknown as { getElementById: unknown }
    const original = doc.getElementById
    const placements: unknown[] = []
    const target = unrendered(placements)
    try {
      doc.getElementById = () => target
      await searchHit('c1')
      expect(placements).toEqual([{ block: 'center' }])
      // Browser scrollIntoView/layout emits scroll, without a wheel, key or pointer action.
      scroller.fire('scrollPassive')
      target.height = 3000
      await settle()
    } finally { doc.getElementById = original }
    expect(placements).toEqual([{ block: 'center' }, { block: 'start' }])
  })

  it('keeps a short one centred while the messages above it render', async () => {
    await settle()
    const doc = (globalThis as unknown as { document: { getElementById: unknown } }).document
    const original = doc.getElementById
    const placements: unknown[] = []
    // Centring puts it 220 px down the 500 px view.
    const target = { isConnected: true, offsetHeight: 60, top: 0,
      getBoundingClientRect() { return { top: this.top } },
      scrollIntoView(options: unknown) { placements.push(options); this.top = 220 } }
    Object.assign(scroller, { getBoundingClientRect: () => ({ top: 0 }) })
    try {
      doc.getElementById = () => target
      await searchHit('c1')
      expect(placements).toEqual([{ block: 'center' }])
      target.top = 40 // the estimated blocks above it rendered at their real, smaller heights
      await settle()
    } finally {
      doc.getElementById = original
    }
    expect(placements).toEqual([{ block: 'center' }, { block: 'center' }])
    expect(target.top).toBe(220)
  })

  it('leaves the view alone when the reader scrolled before it rendered', async () => {
    await settle()
    const doc = (globalThis as unknown as { document: { getElementById: unknown } }).document
    const original = doc.getElementById
    const placements: unknown[] = []
    const target = unrendered(placements)
    try {
      doc.getElementById = () => target
      await searchHit('c1')
      scroller.fire('pointerdown') // the reader took the view
      target.height = 3000
      await settle()
    } finally {
      doc.getElementById = original
    }
    expect(placements).toEqual([{ block: 'center' }])
  })
})

describe('day dividers (1.0.5 L3)', () => {
  it('heads each day\'s first message, so an evening and the next morning read as two days', async () => {
    const odin = (globalThis as unknown as { window: { odin: Record<string, unknown> } }).window.odin
    const at = (id: string, created_at: string): Message => ({ id, role: 'assistant', text: id, created_at })
    const base = (snapshot('c2') as { result: ConversationSnapshot }).result
    odin.snapshotConversation = async () => ({ ok: true, result: { ...base, messages: { items: [
      at('evening', '2026-10-08T22:20:00'), at('late', '2026-10-08T23:59:00'), at('morning', '2026-10-09T07:39:00')
    ], has_more: false } } })
    await store.select('c2'); await flush()
    const nodes = scroller.findAll((node) => node.tag === 'article' || node.props.class === 'day-divider')
    expect(nodes.map((node) => (node.tag === 'article' ? node.textContent() : 'day'))).toEqual(
      ['day', 'evening', 'late', 'day', 'morning'])
  })
})
describe('what stands beside the messages', () => {
  const request = (id: string, role: Message['role'] = 'assistant'): Message => ({ ...message(id), role, request_id: 'turn-1' })

  it('puts the agents a task started above its first answer, once', async () => {
    const { work } = await import('../../src/renderer/src/stores/work')
    const agent = (id: string, conversation_id = 'c1', turn_id = 'turn-1') => ({ kind: 'agent', id, title: `Agent ${id}`, state: 'running', conversation_id, detail: { turn_id } })
    store.state.views.c1!.messages = [request('ask', 'user'), request('first'), request('second')]
    work.items = [agent('a'), agent('b'), agent('elsewhere', 'c2'), agent('loose', 'c1', ''), { ...agent('task'), kind: 'task' }] as never
    await flush()
    const rows = scroller.findAll((node) => node.tag === 'article' || node.props.class === 'agent-shortcut')
    expect(rows.map((node) => node.tag === 'article' ? node.textContent() : 'agents')).toEqual(['ask', 'agents', 'first', 'second'])
    expect(rows[1]!.textContent()).toContain('2 agents')
    work.items = []
  })

  it('offers another try when a chat could not be read', async () => {
    const { odin } = window as unknown as { odin: { snapshotConversation: unknown } }
    const good = odin.snapshotConversation
    odin.snapshotConversation = async () => ({ ok: false, error: { code: 'internal', message: 'The database is busy.', disposition: 'not_dispatched' } })
    await store.select('c2'); await flush()
    expect(mounted.root.textContent()).toContain("Couldn't load from Odin: The database is busy.")
    odin.snapshotConversation = good
    mounted.root.button('Retry').fire('click'); await flush()
    expect(mounted.root.textContent()).toContain('c2-49')
    expect(mounted.root.textContent()).not.toContain("Couldn't load")
  })

  it('leads from a continued thread back to where it began', async () => {
    Object.assign(store.state.conversations.find((c) => c.id === 'c1')!, { inherited_from: { conversation_id: 'c2', title: 'The first talk' } }); await flush()
    expect(mounted.root.textContent()).toContain('A thread continued from “The first talk”.')
    await mounted.root.button('Open the original').fire('click'); await flush()
    expect(store.state.activeId).toBe('c2')
  })

  it('falls back to the person mark on every kind of row when your picture cannot be read', async () => {
    const { displayProfile } = await import('../../src/renderer/src/stores/display-profile')
    const view = store.state.views.c1!, picture = 'data:image/png;base64,bWluZQ=='
    store.state.pending = [{ client_submission_id: 'p', conversation_id: 'c1', text: 'On its way', status: 'sending' }]
    store.applyEvent({ seq: 2, cursor: '2', type: 'request.started', at: '2026-10-05T00:00:00Z', entity: { kind: 'request', id: 'r' }, payload: { conversation_id: 'c1', request_id: 'r', generation: 1 } })
    store.applyEvent({ seq: 3, cursor: '3', type: 'control.receipt', at: '2026-10-05T00:00:01Z', entity: { kind: 'request', id: 'r' },
      payload: { conversation_id: 'c1', request_id: 'r', generation: 1, kind: 'steer', control_command_id: 's', disposition: 'queued', text: 'Also check backups' } })
    displayProfile.user = picture; await flush()
    const avatars = () => scroller.findAll((node) => node.props.class === 'avatar-picture')
    expect(view.running?.request_id).toBe('r')
    expect(avatars()).toHaveLength(2) // the steer and the message on its way
    avatars()[1]!.fire('error'); await flush()
    expect(avatars()).toHaveLength(0)
    displayProfile.user = `${picture}=`; await flush()
    avatars()[0]!.fire('error'); await flush()
    expect(avatars()).toHaveLength(0)
    displayProfile.user = null
  })

  it('stops counting a finished scroll as the reader\'s', async () => {
    await settle()
    scroller.fire('wheelPassive', { deltaY: -900 })
    scroller.scrollTop = 1000; scroller.fire('scrollPassive')
    scroller.fire('scrollend')
    scroller.scrollTop = 4500; scroller.fire('scrollPassive') // the browser moved it: no wish to follow again
    scroller.scrollHeight += 300; resize(); await flush(); await settle()
    expect(scroller.scrollTop).toBe(4500)
  })
})
