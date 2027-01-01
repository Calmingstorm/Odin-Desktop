// An agent's page, its row in the Work list and the shortcut in a chat, with the real work store over a fake bridge.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AgentThread, WorkItem } from '../../src/shared/api'
import { flush, Host, mount, type Mounted } from './component-host'
import { openPage } from './page'

vi.mock('dompurify', () => ({ default: { sanitize: (html: string) => html } }))

const NOW = Date.UTC(2027, 0, 1, 12, 0, 0)
const agent = (id: string, changes: Partial<WorkItem> = {}): WorkItem => ({
  kind: 'agent', id, manager_id: `m-${id}`, manager_generation: 'g1', run_id: `run-${id}`, generation: 1, conversation_id: 'chat',
  title: `Agent ${id}`, state: 'running', started_at: NOW / 1000 - 65, actions: ['cancel', 'steer'], detail: { turn_id: 'turn-1', tool_count: 2 }, ...changes
})
const thread = (rows: AgentThread['rows'] = []): AgentThread => ({ goal: 'Check the disks', rows, partial: false, preview: '' })
const call = (id: string, status = 'succeeded') => ({ kind: 'call' as const, id, tool: 'run_command', summary: `Step ${id}`, arguments: '{}', status, output: '' })

let page: ReturnType<typeof openPage>
let listed: WorkItem[]
let shown: AgentThread | null
let agents: typeof import('../../src/renderer/src/agents')
let work: typeof import('../../src/renderer/src/stores/work')
let store: typeof import('../../src/renderer/src/store')
const workList = vi.fn(async (params?: { agent_id?: string }) => ({ ok: true, result: {
  items: params?.agent_id ? listed.filter((item) => item.id === params.agent_id) : listed, ...(params?.agent_id ? { thread: shown } : {}) } }) as unknown)
const workControl = vi.fn(async (_params: Record<string, unknown>) => ({ ok: true, result: { disposition: 'queued', sequence: 4 } }) as unknown)
const views: Mounted[] = []

beforeEach(async () => {
  vi.resetModules()
  vi.useFakeTimers()
  vi.setSystemTime(NOW)
  page = openPage()
  listed = [agent('one')]
  shown = thread()
  vi.stubGlobal('window', { odin: { workList, workControl } })
  agents = await import('../../src/renderer/src/agents')
  work = await import('../../src/renderer/src/stores/work')
  store = await import('../../src/renderer/src/store')
  store.state.conversations = [{ id: 'chat', title: 'Server care', rev: 1, parent_id: null, unread: 0, archived: false, updated_at: new Date(NOW).toISOString() }]
  await work.loadWork()
  workList.mockClear()
})
afterEach(() => {
  for (const view of views.splice(0)) view.unmount()
  page.close()
  vi.useRealTimers()
  vi.unstubAllGlobals()
  workList.mockClear()
  workControl.mockClear()
})

async function open(item = listed[0]!): Promise<Host> {
  const view = page.show(mount((await import('../../src/renderer/src/components/AgentThread.vue')).default, { item, parent: 'Server care', now: NOW }))
  views.push(view)
  await flush()
  return view.root
}
const text = (root: Host): string => root.textContent().replace(/\s+/g, ' ')
const body = (root: Host): Host => root.querySelector('.thread-body')!

describe('the list of agents', () => {
  it('announces an agent finishing, but not a change in elapsed time', async () => {
    work.showAgents()
    const view = page.show(mount((await import('../../src/renderer/src/components/WorkPanel.vue')).default))
    views.push(view); await flush()
    await vi.advanceTimersByTimeAsync(1600); await flush()
    expect(view.root.querySelector('.agent-announcement')?.textContent() ?? '').toBe('')
    listed = [agent('one', { state: 'completed', actions: [] })]
    await work.loadWork(); await flush()
    expect(view.root.querySelector('.agent-announcement')?.textContent()).toContain('Agent one. Finished.')
  })

  it('keeps keyboard focus inside compact Work when the steering box disappears', async () => {
    work.showAgents('', 'one')
    const view = page.show(mount((await import('../../src/renderer/src/components/WorkPanel.vue')).default, { modal: true }))
    views.push(view); await flush()
    view.root.find('textarea')!.focus()
    listed = [agent('one', { state: 'completed', actions: [] })]
    await work.loadWork(); await flush()
    expect(document.activeElement === (body(view.root) as unknown)).toBe(true)
  })

  it('puts this chat first, then chats with work going on, then the newest; running agents lead', () => {
    const at = (minutes: number) => NOW / 1000 - minutes * 60
    const items = [
      agent('done-new', { conversation_id: 'b', state: 'completed', started_at: at(1) }),
      agent('old', { conversation_id: 'here', state: 'completed', started_at: at(90) }),
      agent('busy', { conversation_id: 'c', started_at: at(50) }),
      agent('newer', { conversation_id: 'here', state: 'completed', started_at: at(30) }),
      agent('running', { conversation_id: 'here', started_at: at(80) }),
      agent('older-chat', { conversation_id: 'd', state: 'failed', started_at: at(200) })
    ]
    const groups = agents.groupsFor([...items, { ...agent('no'), kind: 'task' }], 'here', '')
    expect(groups.map((group) => group.cid)).toEqual(['here', 'c', 'b', 'd'])
    expect(groups[0]!.agents.map((item) => item.id)).toEqual(['running', 'newer', 'old'])
    expect(agents.groupsFor([agent('a'), agent('b', { detail: { turn_id: 'turn-2' } })], 'chat', 'turn-2')[0]!.agents.map((item) => item.id)).toEqual(['b'])
  })

  it('tells time and state in plain words', () => {
    const took = (seconds: number) => agents.elapsed(agent('x', { state: 'completed', started_at: 1000, detail: { ended_at: 1000 + seconds } }), NOW)
    expect([took(0), took(59), took(65), took(3725)]).toEqual(['0s', '59s', '1m 5s', '1h 2m'])
    expect(agents.elapsed(agent('x'), NOW)).toBe('1m 5s')
    expect(agents.elapsed(agent('x', { state: 'completed', detail: {} }), NOW)).toBe('')
    const said = (changes: Partial<WorkItem>) => agents.status(agent('x', changes), NOW)
    expect(said({ detail: { retry_at: NOW / 1000 + 20 } })).toBe('Waiting')
    expect(['running', 'stopping', 'completed', 'cancelled', 'killed', 'failed', 'interrupted'].map((state) => said({ state })))
      .toEqual(['Running', 'Stopping', 'Finished', 'Stopped', 'Stopped', 'Needs attention', 'Needs attention'])
    expect(said({ state: 'completed', settlement: { state: 'settled', resource_release: 'unproven' } as WorkItem['settlement'] })).toBe('Needs attention')
  })

  it('opens the one agent of an answer, or the list of them when there are more', async () => {
    const Shortcut = (await import('../../src/renderer/src/components/AgentShortcut.vue')).default
    const one = mount(Shortcut, { agents: [agent('one')], turn: 'turn-1' }), two = mount(Shortcut, { agents: [agent('one'), agent('two', { state: 'completed' })], turn: 'turn-1' })
    const none = mount(Shortcut, { agents: [], turn: 'turn-1' })
    views.push(one, two, none)
    expect(none.root.find('button')).toBeUndefined()
    expect(text(one.root)).toMatch(/1 agent ?1 running/)
    one.root.find('button')!.fire('click')
    expect(work.work).toMatchObject({ open: true, tab: 'agents', turn: 'turn-1', selected: 'one' })
    expect(text(two.root)).toMatch(/2 agents ?1 running/)
    expect(two.root.find('button')!.props.title).toBe('Agent one, Agent two')
    two.root.find('button')!.fire('click')
    expect(work.work).toMatchObject({ open: true, turn: 'turn-1', selected: '' })
  })

  it('folds a chat away and shows all agents again after one answer was singled out', async () => {
    listed = [agent('one'), agent('two', { detail: { turn_id: 'turn-2' } })]
    await work.loadWork()
    work.showAgents('turn-1')
    const view = page.show(mount((await import('../../src/renderer/src/components/WorkPanel.vue')).default))
    views.push(view)
    await flush()
    const rows = () => view.root.querySelectorAll('.agent-row').map((row) => row.props['data-agent'])
    expect(rows()).toEqual(['one'])
    view.root.querySelector('.turn-filter')!.click(); await flush()
    expect(rows()).toEqual(['one', 'two'])
    const head = view.root.querySelector('.group-head')!
    head.click(); await flush()
    expect(rows()).toEqual([])
    expect(head.props['aria-expanded']).toBe(false)
    head.click(); await flush()
    expect(rows()).toEqual(['one', 'two'])
  })

  it('forgets the unsent words for an agent that is gone', async () => {
    Object.assign(work.work.drafts, { one: 'keep', gone: 'drop' })
    await work.loadWork()
    expect(work.work.drafts).toEqual({ one: 'keep' })
  })
})

describe('an agent page', () => {
  it('resumes reading the open agent and keeps its draft after a lost connection', async () => {
    store.state.app.link = 'ready'
    const root = await open()
    root.find('textarea')!.type('Keep this steering message')
    store.state.app.link = 'reconnecting'
    workList.mockRejectedValueOnce(new Error('disconnected'))
    await vi.advanceTimersByTimeAsync(1300); await flush()
    shown = thread([{ kind: 'update', text: 'Back online' }])
    store.state.app.link = 'ready'
    await flush()
    expect(text(root)).toContain('Back online')
    expect(root.find('textarea')!.value).toBe('Keep this steering message')
  })

  it('shows the run in order, with its tool calls together and the answer that was sent back', async () => {
    shown = { ...thread([
      { kind: 'update', text: 'Looking at the disks.' }, call('a'), call('b', 'failed'),
      { kind: 'steer', sequence: 2, text: 'Also check /data', at: NOW / 1000 },
      { kind: 'parent', sequence: 3, text: 'Hurry up' }, call('c', 'pending'),
      { kind: 'update', text: 'All good.', sent_back: true }, { kind: 'report', text: 'Half done' }
    ] as AgentThread['rows']), partial: true }
    const root = await open()
    const said = text(root)
    const order = ['Check the disks', 'Some earlier details are unavailable', 'Looking at the disks.', '2 tool calls', '· Check details', 'Step a', 'Step b', 'Also check /data', 'Hurry up', '1 tool call', 'Awaiting result', 'Sent back for more work', 'All good.', 'Report', 'Half done']
    expect(order.map((part) => said.indexOf(part)).every((at, i, all) => at >= 0 && (!i || at > all[i - 1]!))).toBe(true)
    expect(root.querySelectorAll('.agent-calls')).toHaveLength(2)
    expect(agents.blocks(null)).toEqual([])
    body(root).fire('click', { target: body(root) }) // nothing to copy there: no fault
  })

  it('sends what was typed on Enter only, and drops the receipt once the agent has it', async () => {
    const root = await open()
    const box = root.find('textarea')!
    const enter = (extra: Record<string, unknown> = {}) => { const preventDefault = vi.fn(); box.fire('keydown', { key: 'Enter', preventDefault, ...extra }); return preventDefault }
    enter()
    await flush()
    expect(workControl).not.toHaveBeenCalled() // nothing typed
    box.type('Skip the backup disk'); await flush()
    expect(enter({ shiftKey: true })).not.toHaveBeenCalled()
    expect(enter({ isComposing: true })).not.toHaveBeenCalled()
    expect(workControl).not.toHaveBeenCalled()
    body(root).scrollHeight = 900
    expect(enter()).toHaveBeenCalledOnce()
    work.work.selected = 'one'
    await flush()
    expect(workControl).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ kind: 'agent', id: 'one', action: 'steer', text: 'Skip the backup disk', from_panel: true, run_id: 'run-one' }))
    expect(box.value).toBe('')
    expect(body(root).scrollTop).toBe(900)
    expect(text(root)).toContain('Steer queued.')
    shown = thread([{ kind: 'steer', sequence: 4, text: 'Skip the backup disk', at: NOW / 1000 }] as AgentThread['rows'])
    await vi.advanceTimersByTimeAsync(1200); await flush()
    expect(text(root)).not.toContain('Steer queued.')
    expect(text(root)).toContain('Skip the backup disk')
  })

  it('keeps the words when the steer is refused, and stops the agent by its own button', async () => {
    const root = await open()
    workControl.mockResolvedValueOnce({ ok: false, error: { code: 'not_running', message: 'The agent has ended.' } })
    root.find('textarea')!.type('One more thing'); await flush()
    root.find('form')!.fire('submit', { preventDefault: vi.fn() }); await flush()
    expect(root.find('textarea')!.value).toBe('One more thing')
    expect(text(root)).toContain('The agent has ended.')
    root.named('Stop agent: Agent one').click(); await flush()
    expect(workControl).toHaveBeenLastCalledWith(expect.objectContaining({ id: 'one', action: 'cancel' }))
  })

  it('says when it cannot refresh, and reads again only while the window is visible', async () => {
    const root = await open()
    expect(workList).toHaveBeenCalledTimes(1)
    page.page.hidden = true
    await vi.advanceTimersByTimeAsync(1200 + 1500 * 3)
    expect(workList).toHaveBeenCalledTimes(1)
    page.page.hidden = false
    workList.mockRejectedValueOnce(new Error('closed'))
    await vi.advanceTimersByTimeAsync(1500); await flush()
    expect(root.querySelector('[role="alert"]')!.textContent()).toBe('Could not refresh this agent. Check your connection.')
    expect(root.find('textarea')).toBeUndefined() // no steering an agent that may be gone
  })

  it('reads a finished agent once, without a box to type in, and dismisses it', async () => {
    listed = [agent('one', { state: 'completed', actions: ['dismiss'], detail: { ended_at: NOW / 1000 } })]
    await work.loadWork()
    work.work.notes['agent:one'] = 'Steer queued; the agent hasn\'t read it yet. (sequence 9)'
    shown = thread([{ kind: 'result', text: 'All **fine**', at: NOW / 1000 }] as AgentThread['rows'])
    workList.mockClear()
    const root = await open()
    await vi.advanceTimersByTimeAsync(10_000)
    expect(workList).toHaveBeenCalledTimes(1)
    expect(text(root)).toContain('Final result')
    expect(root.querySelector('.md')!.props.innerHTML).toContain('<strong>fine</strong>')
    expect(text(root)).toContain('Steer was queued. Delivery not confirmed.')
    delete work.work.notes['agent:one']; await flush()
    expect(text(root)).toContain('Read-only · Agent finished')
    expect(root.find('textarea')).toBeUndefined()
    root.button('Dismiss from Work').click(); await flush()
    expect(workControl).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ id: 'one', action: 'dismiss' }))
  })

  it('goes to the parent chat and closes Work, unless another chat was opened meanwhile', async () => {
    const history = new Host('section')
    history.props.id = 'conversation-history'; history.parent = page.body; page.body.children.push(history)
    const snapshot = vi.fn(async () => ({ ok: false, error: { code: 'not_found', message: 'gone' } }))
    Object.assign((globalThis as unknown as { window: { odin: object } }).window.odin, { snapshotConversation: snapshot, getDraft: async () => ({ ok: true, result: { text: '' } }), markRead: async () => ({ ok: false, error: { code: 'x', message: '' } }) })
    const root = await open()
    work.work.open = true
    const parent = root.querySelector('.parent')!
    expect(text(parent)).toBe('Parent chat · Server care')
    parent.focus()
    await parent.click(); await flush()
    expect(store.state.activeId).toBe('chat')
    expect(work.work.open).toBe(false)
    expect(page.page.activeElement).toBe(history)
    work.work.open = true
    await parent.click(); await flush() // focus is elsewhere by now: Work stays as the reader left it
    expect(work.work.open).toBe(true)
  })
})
