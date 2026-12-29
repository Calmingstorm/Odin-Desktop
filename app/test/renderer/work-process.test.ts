import { afterEach, expect, it, vi } from 'vitest'
import type { WorkItem } from '../../src/shared/api'
import { flush, mount, type Mounted } from './component-host'

let view: Mounted | undefined
afterEach(() => {
  view?.unmount()
  vi.unstubAllGlobals()
})

it('moves a restarted machine’s job to Finished with the failure reason and no Stop action', async () => {
  vi.resetModules()
  const job: WorkItem = {
    kind: 'process', id: 'job', title: 'Run report', state: 'running', actions: ['stop'],
    detail: { host: 'remote', exit_code: null, termination_reason: null }
  }
  let items = [job]
  vi.stubGlobal('window', { odin: { workList: async () => ({ ok: true, result: { items } }) } })
  vi.stubGlobal('document', { activeElement: null, body: {}, getElementById: vi.fn() })
  const { loadWork } = await import('../../src/renderer/src/stores/work')
  await loadWork()
  view = mount((await import('../../src/renderer/src/components/WorkList.vue')).default, { sections: true })
  expect(view.root.textContent()).toContain('Running now')
  expect(view.root.button('Stop')).toBeDefined()
  items = [{ ...job, state: 'failed', actions: [], settlement: { state: 'settled', resource_release: 'confirmed' },
    detail: { host: 'remote', exit_code: null, termination_reason: 'remote machine was restarted' } }]
  await loadWork()
  await flush()
  const text = view.root.textContent()
  expect(text).toContain('Finished')
  expect(text).toContain('Failed')
  expect(text).toContain('remote machine was restarted')
  expect(text).not.toContain('Stop')
  expect(text).not.toContain('The outcome is not confirmed.')
})
