import { describe, expect, it } from 'vitest'
import type { ToolEntry } from '../../src/renderer/src/store'
import { activitySummary, groupActivity, groupLabel, groupStatus, type Run } from '../../src/renderer/src/tool-groups'

const read = (id: string, name: string): ToolEntry => ({ invocation_id: id, tool: 'read_file', summary: `Read ${name}`, outcome: 'success' })
const a = read('a', 'File.txt'), b = read('b', 'File2.txt')
const patch: ToolEntry = { invocation_id: 'p', tool: 'apply_patch', summary: 'Patch 9 files', outcome: 'success' }
const call = (entry: ToolEntry) => ({ kind: 'call' as const, call: entry })
describe('activity summaries', () => {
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
