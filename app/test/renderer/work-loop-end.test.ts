import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import type { WorkItem } from '../../src/shared/api'
import { flush, mount, type Mounted } from './component-host'

let view: Mounted
let store: typeof import('../../src/renderer/src/stores/work')
const loop: WorkItem = {
  kind: 'loop', id: 'a', title: 'Check the backup', conversation_id: 'chat',
  state: 'running', actions: ['stop'], detail: { mode: 'silent', iteration_count: 1 }
}

beforeEach(async () => {
  vi.resetModules()
  vi.stubGlobal('window', { odin: {} })
  vi.stubGlobal('document', { activeElement: null })
  store = await import('../../src/renderer/src/stores/work')
})

afterEach(() => { view?.unmount(); vi.unstubAllGlobals() })

it.each([true, false])('shows the public ending in both Work views (sections=%s)', async (sections) => {
  store.work.items = [loop]
  view = mount((await import('../../src/renderer/src/components/WorkList.vue')).default, { sections })
  expect(view.root.textContent()).toContain('Stop')
  for (const [state, label, ending] of [
    ['error', 'Failed', 'all of them failed. Error: The backup host did not answer.'],
    ['completed', 'Done', 'the last one failed. Error: The backup host did not answer.']
  ] as const) {
    const notice = `Loop \`abc\` ended after 4 iterations and ${ending}`
    store.work.items = [{ ...loop, state, actions: [], detail: { end_notice: notice, history: 'private draft' } }]
    await flush()
    const text = view.root.textContent()
    expect(text).toContain(sections ? 'Finished' : 'Loops')
    expect(text).toContain(label)
    expect(text).toContain(notice)
    expect(text).not.toContain('private draft')
    expect(text).not.toContain('Stop')
    expect(store.activeCount()).toBe(0)
  }
})

it.each(['task', 'workflow'] as const)('shows updated %s progress, not internal records', async (kind) => {
  const task: WorkItem = { ...loop, kind, actions: ['cancel'], detail: { current_step: 0, steps: 3 } }
  store.work.items = [task]
  view = mount((await import('../../src/renderer/src/components/WorkList.vue')).default, { sections: true })
  expect(view.root.textContent()).toContain('Step 1 of 3')
  store.work.items = [{ ...task, detail: { progress: 'Step 2/3\nBackup verified', binding: 'internal' } }]
  await flush()
  expect(view.root.textContent()).toContain('Step 2/3\nBackup verified')
  expect(view.root.textContent()).not.toContain('internal')
  store.work.items = [{ ...task, detail: { results: 3, steps: 3, progress: 'Task (DONE)' } }]
  await flush()
  expect(view.root.textContent()).toContain('Finishing…')
  expect(view.root.textContent()).not.toContain('(DONE)')
  store.work.items = [{ ...task, state: 'failed', actions: [], detail: { results: 2, steps: 3 } }]
  await flush()
  expect(view.root.textContent()).toContain('2 of 3 steps reported')
})
