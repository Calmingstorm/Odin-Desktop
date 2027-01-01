import { describe, expect, it } from 'vitest'
import type { ToolEntry } from '../../src/renderer/src/store'
import { activitySummary, groupActivity, groupLabel, groupStatus, type Run } from '../../src/renderer/src/tool-groups'

const read = (id: string, name: string): ToolEntry => ({ invocation_id: id, tool: 'read_file', summary: `Read ${name}`, outcome: 'success' })
const a = read('a', 'File.txt'), b = read('b', 'File2.txt')
const patch: ToolEntry = { invocation_id: 'p', tool: 'apply_patch', summary: 'Patch 9 files', outcome: 'success' }
const call = (entry: ToolEntry) => ({ kind: 'call' as const, call: entry })
describe('activity summaries', () => {
  it('names agent waits alongside other work, without claiming an unfinished or failed wait succeeded', () => {
    const wait: ToolEntry = { invocation_id: 'w', tool: 'wait_for_agents', summary: 'Wait for agents', outcome: 'success' }
    expect(activitySummary([wait], 0)).toBe('Waited for agents')
    expect(activitySummary([a, wait, { ...wait, invocation_id: 'w2' }], 1)).toBe('Read 1 file · Waited for agents 2 times · 1 update')
    expect(activitySummary([{ ...wait, outcome: undefined }, { ...wait, invocation_id: 'w2', outcome: 'failure' }], 0)).toBe('2 agent waits')
    expect(activitySummary([a, patch, wait, { ...wait, invocation_id: 'r', tool: 'get_agent_results' }], 0)).toBe('Read 1 file · Patched 9 files · Waited for agents · +1 more')
  })
  it.each([
    ['send_to_agent', 'get_agent_results', '1 agent message · 1 agent result read'],
    ['delegate_task', 'list_tasks', '1 task delegation · 1 task check'],
    ['browser_read_table', 'browser_click', '1 table read · 1 browser click'],
    ['browser_fill', 'browser_fill', '2 form entries'],
    ['email_search', 'email_search', '2 email searches'],
    ['read_conversation', 'invoke_skill', '1 chat read · 1 skill call'],
    ['parse_time', 'update_schedule', '1 time conversion · 1 schedule change'],
    ['ingest_document', 'audio_library', '1 document import · 1 audio library action'],
    ['list_loops', 'custom_tool', '1 loop check · 1 other action']
  ])('names %s and %s in mixed activity', (first, second, expected) => {
    expect(activitySummary([{ invocation_id: '1', tool: first, summary: first }, { invocation_id: '2', tool: second, summary: second }], 0)).toBe(expected)
  })
  it('keeps calls in sequence and stops grouping across a note or another tool', () => {
    const note = { kind: 'update' as const, message: { id: 'm', role: 'update' as const, text: 'Progress', created_at: '' } }
    const groups = groupActivity([call(a), call(b), note, call(read('c', 'File.txt')), call(patch), call(read('d', 'File2.txt'))])
    expect(groups.map(g => g.kind === 'run' ? g.calls.map(c => c.invocation_id) : g.message.id)).toEqual([['a','b'], 'm', ['c'], ['p'], ['d']])
    expect(groupLabel(groups[0] as Run)).toBe('Read File.txt, File2.txt')
  })
  it('counts successful file operations, not failures, repeat ranges or unknown outcomes as unique files', () => {
    expect(activitySummary([a,b,patch], 1)).toBe('Read 2 files · Patched 9 files · 1 update')
    expect(activitySummary([a,read('c','File.txt from line 20'), { ...patch, outcome: 'failure' }], 0)).toBe('2 file reads · 1 patch operation')
    const run = groupActivity([call({ ...a, outcome: 'failure' }), call({ ...b, outcome: undefined })])[0] as Run
    expect(groupStatus(run, true)).toBe('1 failed · 1 running')
    expect(groupStatus(run, false)).toBe('1 failed · 1 stopped')
  })
})
