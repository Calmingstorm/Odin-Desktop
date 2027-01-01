// Mount the actual detail/output card. Unknown/late reads never execute a tool.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { reactive } from 'vue'
import type { ToolEntry } from '../../src/renderer/src/store'
import type { Result, ToolDetail } from '../../src/shared/api'
import { flush, mount, type Mounted } from './component-host'

let mounted: Mounted
const pending: Array<(result: Result<ToolDetail>) => void> = []
const entry = { invocation_id: 'invocation', tool: 'run_command', summary: 'run_command', outcome: 'success' as const }
type Entry = typeof entry
const detail = (text: string): Result<ToolDetail> => ({ ok: true, result: {
  tool: 'run_command', arguments: { command: 'pwd' },
  previews: [{ label: 'Output preview', text, truncated: false }], output: {}
} })

beforeEach(async () => {
  pending.length = 0
  ;(globalThis as unknown as { window: unknown }).window = { odin: {
    toolDetail: vi.fn(() => new Promise((resolve) => pending.push(resolve as (r: Result<ToolDetail>) => void)))
  } }
  const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
  mounted = mount(component, { entries: [entry], requestId: 'request' })
  await flush()
  await open()
})

async function open(): Promise<void> {
  const button = mounted.root.findAll((n) => n.props.class === 'tools-toggle')[0]!
  expect(button.props['aria-expanded']).toBe(false)
  expect(mounted.root.find('ul')).toBeUndefined()
  button.fire('click')
  await flush()
}

async function unfold(): Promise<void> {
  const button = mounted.root.findAll(node => node.props.class === 'run-toggle')[0]!
  expect(button.props['aria-expanded']).toBe(false)
  expect(mounted.root.findAll(node => node.props.class === 'tool-row')).toHaveLength(0)
  button.fire('click')
  await flush()
  expect(window.odin.toolDetail).not.toHaveBeenCalled()
}

afterEach(() => mounted.unmount())

describe('retained tool details', () => {
  it('names the disclosure from the displayed summary and current counts, in order', async () => {
    mounted.unmount()
    const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
    const entries = reactive<ToolEntry[]>([{ invocation_id: 'one', tool: 'echo', summary: 'echo 60 characters' }])
    mounted = mount(component, { entries, requestId: 'request', live: true })
    const button = mounted.root.findAll(n => n.props.class === 'tools-toggle')[0]!
    expect(button.props['aria-label']).toBeUndefined()
    expect(button.textContent()).toMatch(/^echo 60 characters\s*1 running\s*· Tool activity$/)
    entries.push({ ...entry, outcome: 'failure' }); await flush()
    expect(button.textContent()).toMatch(/^1 other action · 1 command\s*1 running\s*1 failed or uncertain\s*· Tool activity$/)
  })

  it('shows the tool name only once when the summary repeats it', () => {
    const row = mounted.root.findAll((node) => node.props.class === 'tool-row')[0]!
    expect(row.textContent().match(/run_command/g)).toHaveLength(1)
    expect(row.findAll((node) => node.props.class === 'summary')[0]!.textContent()).toBe('Run a shell command')
    expect(window.odin.toolDetail).not.toHaveBeenCalled()
  })

  it('retains a distinct summary and deduplicates whitespace-padded names', async () => {
    mounted.unmount()
    const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
    mounted = mount(component, { entries: [{ ...entry, summary: '  run_command  ' },
      { ...entry, invocation_id: 'second', summary: 'Check disk usage' }], requestId: 'request', live: true })
    await open()
    await unfold()
    const rows = mounted.root.findAll((node) => node.props.class === 'tool-row')
    expect(rows[0]!.textContent().match(/run_command/g)).toHaveLength(1)
    expect(rows[1]!.textContent()).toContain('Check disk usage')
  })

  it('does not let an old read replace a collapsed and reopened invocation', async () => {
    const toggle = mounted.setup.toggle as (value: Entry) => Promise<void>
    const first = toggle(entry)
    await flush()
    await toggle(entry) // collapse while the first read is still unanswered
    const second = toggle(entry)
    await flush()
    pending[1]!(detail('new read'))
    await second
    pending[0]!(detail('old read'))
    await first
    await flush()
    expect(mounted.root.textContent()).toContain('new read')
    expect(mounted.root.textContent()).not.toContain('old read')
    expect(window.odin.toolDetail).toHaveBeenCalledTimes(2)
  })

  it('shows the real service refusal instead of invented detail/output', async () => {
    const toggle = mounted.setup.toggle as (value: Entry) => Promise<void>
    const read = toggle(entry)
    pending[0]!({ ok: false, error: { code: 'not_found', message: 'Tool detail is unavailable' } })
    await read
    await flush()
    expect(mounted.root.textContent()).toContain('Tool detail is unavailable')
    expect(mounted.root.textContent()).not.toContain('Show full output')
  })
})

describe('reads that fail or come late', () => {
  const toggle = (value: Entry) => (mounted.setup.toggle as (value: Entry) => Promise<void>)(value)
  const replace = (answer: unknown) => vi.mocked(window.odin.toolDetail).mockImplementation(answer as typeof window.odin.toolDetail)

  it('says when Odin could not be reached and reads again on request', async () => {
    replace(async () => { throw new Error('closed') })
    await toggle(entry); await flush()
    expect(mounted.root.textContent()).toContain('Could not reach Odin to read this call.')
    replace(async () => detail('second try'))
    mounted.root.button('Retry reading').fire('click'); await flush()
    expect(mounted.root.textContent()).toContain('second try')
    expect(mounted.root.textContent()).not.toContain('Could not reach Odin')
  })

  it('keeps the loaded pages when the next page of output cannot be read', async () => {
    const paged = detail('first lines') as { ok: true; result: ToolDetail }
    paged.result.output = { cursor: 'page-1' }
    replace(async () => paged)
    const toolOutput = vi.fn().mockRejectedValueOnce(new Error('closed')).mockResolvedValueOnce({ ok: true, result: { text: 'the rest', next_cursor: null } })
    Object.assign(window.odin, { toolOutput })
    await toggle(entry); await flush()
    const more = mounted.setup.more as (id: string, tool: string) => Promise<void>
    await more('invocation', 'run_command'); await flush()
    expect(mounted.root.textContent()).toContain('Could not reach Odin to read this page. Try again.')
    await more('invocation', 'run_command'); await flush()
    expect(toolOutput).toHaveBeenCalledTimes(2)
    expect(mounted.root.textContent()).not.toContain('Could not reach Odin')
  })

  it('waits for the saved output of a call that just ended, three times at most', async () => {
    vi.useFakeTimers()
    try {
      mounted.unmount()
      const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
      mounted = mount(component, { entries: [{ ...entry, duration_ms: 125_000 }], requestId: 'request', live: true })
      await open()
      const reads = vi.mocked(window.odin.toolDetail)
      const early = { ok: true, result: { tool: 'run_command', arguments: {}, pending: true, output: {}, previews: [] } }
      replace(async () => early)
      await toggle(entry)
      for (const wait of [100, 300, 900]) await vi.advanceTimersByTimeAsync(wait)
      await vi.advanceTimersByTimeAsync(10_000); await flush()
      expect(reads).toHaveBeenCalledTimes(4)
      expect(mounted.root.textContent()).toContain('No final output has been saved yet.')
      expect(mounted.root.textContent()).toContain('2m 5s')
      await toggle(entry); reads.mockClear() // folded
      replace(async () => reads.mock.calls.length < 2 ? early : detail('saved now'))
      await toggle(entry); await vi.advanceTimersByTimeAsync(100); await flush()
      expect(mounted.root.textContent()).toContain('saved now')
      await vi.advanceTimersByTimeAsync(10_000)
      expect(reads).toHaveBeenCalledTimes(2)
    } finally { vi.useRealTimers() }
  })
})

describe('unsettled calls (1.0.5 L10)', () => {
  it('keeps an inspected call visible as siblings arrive and ignores late replies after folding a group', async () => {
    const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
    mounted.unmount()
    const entries = reactive<ToolEntry[]>([{ invocation_id: 'a', tool: 'read_file', summary: 'Read one.txt' }])
    mounted = mount(component, { entries, requestId: 'request', live: true })
    await open()
    const inFlight = mounted.root.findAll(node => node.props.class === 'tool-row')[0]!.fire('click')
    entries.push({ invocation_id: 'b', tool: 'read_file', summary: 'Read two.txt' })
    await flush()
    const group = mounted.root.findAll(node => node.props.class === 'run-toggle')[0]!
    expect(group.props['aria-expanded']).toBe(true)
    expect(group.textContent()).toContain('Read one.txt, two.txt')
    expect(mounted.root.findAll(node => node.props.class === 'tool-row')).toHaveLength(2)
    group.fire('click'); await flush()
    pending[0]!(detail('late response')); await inFlight; await flush()
    expect(group.props['aria-expanded']).toBe(false)
    expect(mounted.root.textContent()).not.toContain('late response')
    expect(window.odin.toolDetail).toHaveBeenCalledTimes(1)
  })

  it('shows inputs while running and refreshes the opened row only, even when calls settle in reverse order', async () => {
    const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
    mounted.unmount()
    const entries = reactive<ToolEntry[]>(['a', 'b'].map((invocation_id) => ({ invocation_id, tool: 'run_command', summary: 'Check disk space' })))
    mounted = mount(component, { entries, requestId: 'request', live: true })
    await open()
    await unfold()
    expect(window.odin.toolDetail).not.toHaveBeenCalled()
    const read = mounted.root.findAll((n) => n.props.class === 'tool-row')[0]!.fire('click')
    pending[0]!({ ok: true, result: { tool: 'run_command', arguments: { command: 'df -h' }, pending: true, output: {}, previews: [] } })
    await read; await flush()
    expect(mounted.root.textContent()).toContain('df -h')
    expect(mounted.root.textContent()).toContain('Waiting for output')
    entries[1]!.outcome = 'failure'; await flush()
    expect(window.odin.toolDetail).toHaveBeenCalledTimes(1)
    entries[0]!.outcome = 'success'; await flush()
    expect(window.odin.toolDetail).toHaveBeenLastCalledWith({ request_id: 'request', invocation_id: 'a' })
    pending[1]!(detail('completed output')); await flush()
    expect(mounted.root.textContent()).toContain('completed output')
    expect(mounted.root.textContent()).not.toContain('Waiting for output')
    expect(window.odin.toolDetail).toHaveBeenCalledTimes(2)
  })

  it('reads running only while its request runs; after Stop the call reads stopped', async () => {
    const component = (await import('../../src/renderer/src/components/ToolActivity.vue')).default
    const waiting = { invocation_id: 'wait', tool: 'wait_for_agents', summary: 'wait_for_agents' }
    for (const [live, label, symbol] of [[true, 'running', '…'], [false, 'stopped', '–']] as const) {
      mounted.unmount()
      mounted = mount(component, { entries: [waiting, entry], requestId: 'request', live })
      await flush()
      await open()
      const items = mounted.root.findAll((node) => node.tag === 'li')
      expect(items.map((node) => node.props.class)).toEqual([`tool ${label}`, 'tool success'])
      expect(items[0]!.textContent()).toContain(`${label}. Show arguments and output.`)
      expect(items[0]!.findAll((node) => node.props.class === 'mark')[0]!.textContent()).toBe(symbol)
    }
  })
})
