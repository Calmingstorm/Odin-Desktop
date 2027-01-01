// The status bar's facts, driven through a fake bridge: a refresh started later always answers instead.
import { beforeEach, describe, expect, it, vi } from 'vitest'
import type { CoreStatus, Result, UsageResult } from '../../src/shared/api'
import { flush, mount } from './component-host'

type Deferred<T> = { promise: Promise<T>; resolve: (value: T) => void }
function deferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((r) => (resolve = r))
  return { promise, resolve }
}

let statuses: Array<Deferred<Result<CoreStatus>>>
let usages: Array<Deferred<Result<UsageResult>>>

const core = (version: string): Result<CoreStatus> => ({ ok: true, result: { phase: 'ready', core_instance_id: 'core-1', version, capabilities: [] } as CoreStatus })
const usage = (tokens: number): Result<UsageResult> => ({ ok: true, result: { period: '24h', tokens: { total: tokens } } as unknown as UsageResult })

beforeEach(() => {
  vi.resetModules()
  statuses = []
  usages = []
  ;(globalThis as unknown as { window: unknown }).window = {
    odin: {
      status: () => {
        const next = deferred<Result<CoreStatus>>()
        statuses.push(next)
        return next.promise
      },
      usage: () => {
        const next = deferred<Result<UsageResult>>()
        usages.push(next)
        return next.promise
      }
    }
  }
})

describe('review round 2: status refreshes', () => {
  it('keeps the current model and provider verdict when cleanup is acknowledged', async () => {
    const { state } = await import('../../src/renderer/src/store')
    const { refreshStatus, status } = await import('../../src/renderer/src/stores/status')
    const CleanupNotice = (await import('../../src/renderer/src/components/CleanupNotice.vue')).default
    state.app = { link: 'ready', coreInstanceId: 'core-1', noTray: false, unreceipted: 1,
      cleanupWarning: { id: 'notice', at: '2027-01-01T00:00:00Z', records: [] } }
    const model = { main: 'local', effort: '', provider: 'ollama' }
    const providers = [{ name: 'ollama', health: 'degraded' }]
    const pending = refreshStatus()
    state.app = { ...state.app, unreceipted: 0 }
    statuses[0]!.resolve({ ok: true, result: { phase: 'ready', core_instance_id: 'core-1', version: '1', capabilities: [], model, providers } })
    usages[0]!.resolve(usage(20))
    await pending
    expect(status.core?.model).toEqual(model)
    Object.assign(window.odin, { acknowledgeCleanup: async () => ({ ok: true, result: { ...state.app, cleanupWarning: null } }) })
    const notice = mount(CleanupNotice)
    await notice.root.button('Acknowledge').fire('click')
    await flush()
    expect(notice.root.find('section')).toBeUndefined()
    expect(status.epoch).toBe(state.recoveryEpoch)
    expect(status.core).toMatchObject({ model, providers })
    expect(statuses).toHaveLength(1)
    notice.unmount()
  })

  it.each(['link', 'coreInstanceId', 'recoveryEpoch'])('still invalidates cached and in-flight status on a change of %s', async (field) => {
    const { state } = await import('../../src/renderer/src/store')
    const { refreshStatus, status } = await import('../../src/renderer/src/stores/status')
    state.app = { link: 'ready', coreInstanceId: 'core-1', noTray: false, unreceipted: 0 }
    const first = refreshStatus()
    statuses[0]!.resolve(core('current'))
    usages[0]!.resolve(usage(20))
    await first
    expect(status.core?.version).toBe('current')
    const pending = refreshStatus()
    if (field === 'link') state.app.link = 'reconnecting'
    else if (field === 'coreInstanceId') state.app.coreInstanceId = 'core-2'
    else state.recoveryEpoch++
    expect(status.core).toBeNull()
    statuses[1]!.resolve(core('late'))
    usages[1]!.resolve(usage(30))
    await pending
    expect(status.core).toBeNull()
    expect(status.epoch).toBe(-1)
  })

  it('never lets an older refresh that answers late replace a newer one', async () => {
    const { refreshStatus, status } = await import('../../src/renderer/src/stores/status')
    const older = refreshStatus()
    const newer = refreshStatus()
    statuses[1]!.resolve(core('new'))
    usages[1]!.resolve(usage(20))
    await newer
    statuses[0]!.resolve(core('old'))
    usages[0]!.resolve(usage(10))
    await older
    expect(status.core?.version).toBe('new')
    expect((status.usage as unknown as { tokens: { total: number } }).tokens.total).toBe(20)
  })
})
