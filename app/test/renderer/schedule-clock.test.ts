// Drive the mounted editor through the same controls as the release. Only IPC is simulated.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ScheduleRow, ScheduleSave } from '../../src/shared/api'
import { flush, mount, type Mounted } from './component-host'

const row: ScheduleRow = {
  id: 'weekly', description: 'Report', action: 'reminder', channel_id: 'c1', created_at: '2026-01-01T00:00:00Z',
  cron: '0 9 * * *', timezone: 'America/New_York', next_run: '2027-01-02T14:00:00+00:00'
}
const ok = <T>(result: T) => ({ ok: true as const, result })
const validate = vi.fn(async (_request: unknown) => ok({ valid: true, next_runs: [] as string[] }))
const save = vi.fn(async (_request: ScheduleSave) => ok(row))
let view: Mounted
let schedules: (typeof import('../../src/renderer/src/stores/schedules'))['schedules']

beforeEach(async () => {
  vi.resetModules()
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
  vi.clearAllMocks()
  vi.stubGlobal('document', { activeElement: null })
  vi.stubGlobal('window', { odin: { schedulesList: async () => ok([row]), schedulesValidateCron: validate, schedulesSave: save } })
  const { state } = await import('../../src/renderer/src/store')
  state.activeId = 'c1'
  state.conversations = [{ id: 'c1', title: 'First' }] as typeof state.conversations
  const { settings } = await import('../../src/renderer/src/stores/settings')
  settings.meta = { fields: [{ path: 'timezone', desired: 'Europe/Paris' }] } as never
  schedules = (await import('../../src/renderer/src/stores/schedules')).schedules
  view = mount((await import('../../src/renderer/src/views/settings/Work.vue')).default)
  await flush()
  const resolved = Intl.DateTimeFormat().resolvedOptions()
  vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({ ...resolved, timeZone: 'Asia/Calcutta' })
})
afterEach(() => {
  view.unmount()
  vi.restoreAllMocks()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const zone = () => view.root.findAll(h => h.props.list === 'zones')[0]!
const cron = () => view.root.findAll(h => h.props.placeholder === '0 9 * * 1-5')[0]!
const description = () => view.root.findAll(h => h.props.maxlength === '500')[0]!
const dialog = () => view.root.find('dialog')!.textContent()
async function click(text: string) {
  const button = view.root.button(text)
  expect(button.props.disabled).toBeFalsy()
  button.fire('click')
  await flush()
}
async function preview() {
  await flush()
  await vi.advanceTimersByTimeAsync(400)
  await flush()
}

describe('schedule editor saves', () => {
  it.each([null, 'America/New_York', 'Asia/Calcutta'])('release parity: edits only the description with saved zone %s', async timezone => {
    schedules.list = [{ ...row, timezone }]
    await flush()
    await click('Edit')
    expect(zone().value).toBe(timezone ?? '')
    description().type('New title')
    await click('Save')
    expect(save).toHaveBeenCalledExactlyOnceWith({ id: row.id, description: 'New title' })
  })

  it.each([null, 'Asia/Calcutta'])('release parity: changing cron keeps saved zone %s', async timezone => {
    schedules.list = [{ ...row, timezone }]
    await flush()
    await click('Edit')
    cron().type('0 10 * * *')
    await click('Save')
    expect(save).toHaveBeenCalledExactlyOnceWith({ id: row.id, cron: '0 10 * * *', ...(timezone ? { cron_timezone: timezone } : {}) })
  })

  it.each(['', ' Asia/Kathmandu '])('release parity: creates with explicit input [%s]', async input => {
    await click('New schedule')
    description().type('Morning')
    cron().type(row.cron!)
    zone().type(input)
    await click('Create')
    expect(save).toHaveBeenCalledExactlyOnceWith({ action: 'reminder', description: 'Morning', channel_id: 'c1', cron: row.cron,
      ...(input ? { cron_timezone: input.trim() } : {}) })
  })

  it('release parity: starts and saves in the General time zone even when the computer uses another', async () => {
    await click('New schedule')
    expect(zone().value).toBe('Europe/Paris')
    description().type('Morning')
    cron().type(row.cron!)
    await preview()
    expect(validate).toHaveBeenCalledExactlyOnceWith({ expression: row.cron, timezone: 'Europe/Paris' })
    await click('Create')
    expect(save).toHaveBeenCalledExactlyOnceWith({ action: 'reminder', description: 'Morning', channel_id: 'c1', cron: row.cron, cron_timezone: 'Europe/Paris' })
  })

  it.each([undefined, '', '  '])('uses the current computer zone name when General time zone is %j', async desired => {
    const { settings } = await import('../../src/renderer/src/stores/settings')
    settings.meta = { fields: desired === undefined ? [] : [{ path: 'timezone', desired }] } as never
    await click('New schedule')
    expect(zone().value).toBe('Asia/Kolkata')
    description().type('Morning')
    cron().type(row.cron!)
    await click('Create')
    expect(save).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ cron_timezone: 'Asia/Kolkata' }))
  })

  it('keeps a chat-created digest attached to its owner when editing its name', async () => {
    schedules.list = [{ ...row, action: 'digest' }]
    await flush()
    expect(view.root.textContent()).toContain('Digest')
    await click('Edit')
    description().type('Disk and memory')
    await click('Save')
    expect(save).toHaveBeenCalledExactlyOnceWith({ id: row.id, description: 'Disk and memory' })
  })

  it('clearing a saved zone previews UTC and explicitly replaces the previous zone on save', async () => {
    await click('Edit')
    zone().type('  ')
    await preview()
    expect(validate).toHaveBeenCalledExactlyOnceWith({ expression: row.cron })
    await click('Save')
    expect(save).toHaveBeenCalledExactlyOnceWith({ id: row.id, cron: row.cron, cron_timezone: 'UTC' })
  })
})

describe('cron preview', () => {
  it('keeps every remaining wall time and offset returned by Core, including the repeated hour', async () => {
    const runs = ['2027-11-07T01:00:00-04:00', '2027-11-07T01:30:00-04:00', '2027-11-07T01:00:00-05:00', '2027-11-07T01:30:00-05:00']
    validate.mockResolvedValueOnce(ok({ valid: true, next_runs: runs }))
    await click('New schedule')
    cron().type('*/30 1 7 11 * 0 2027')
    zone().type(' America/New_York ')
    await preview()
    expect(validate).toHaveBeenCalledExactlyOnceWith({ expression: '*/30 1 7 11 * 0 2027', timezone: 'America/New_York' })
    expect(dialog()).toContain('Next: America/New_York (4 runs remaining)')
    for (const run of runs) expect(dialog()).toContain(`${run.slice(0, 10)} ${run.slice(11, 19)} UTC${run.slice(19)}`)
    zone().type('UTC')
    await flush()
    expect(dialog()).not.toContain('runs remaining')
  })

  it('shows the last run, then explains a successful IPC response with valid=false without blocking an unrelated edit', async () => {
    schedules.list = [{ ...row, cron: '0 9 2 1 * 0 2027', timezone: null }]
    await flush()
    validate.mockResolvedValueOnce(ok({ valid: true, next_runs: ['2027-01-02T09:00:00+00:00'] }))
    await click('Edit')
    await preview()
    expect(dialog()).toContain('Next: UTC (1 run remaining)')
    await click('Cancel')
    await click('Edit')
    expect(dialog()).not.toContain('1 run remaining')
    validate.mockResolvedValueOnce(ok({ valid: false, next_runs: [] }))
    await preview()
    expect(cron().props['aria-invalid']).toBe('true')
    expect(dialog()).toContain('no future runs')
    description().type('Past report')
    await click('Save')
    expect(save).toHaveBeenCalledExactlyOnceWith({ id: row.id, description: 'Past report' })
  })
})

describe('stored instants and retries', () => {
  const retry_at = '2027-01-02T13:30:00+00:00'
  it('shows the retry before the regular slot, last run and receipt in the cron zone', async () => {
    const failed = { ...row, retry_at, last_run: '2027-01-01T14:00:00+00:00' }
    schedules.list = [failed]
    await flush()
    const text = view.root.textContent()
    const local = (iso: string) => new Date(iso).toLocaleString(undefined, { timeZone: 'America/New_York', timeZoneName: 'longOffset',
      year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' })
    expect(text).toContain(`Next retry: ${local(retry_at)}. Regular slot: ${local(row.next_run!)}.`)
    expect(text).toContain(`Last ran ${local(failed.last_run)}`)
    save.mockResolvedValueOnce(ok(failed))
    await click('Edit')
    description().type('Updated')
    await click('Save')
    expect(view.root.textContent()).toContain(`Saved. Next retry: ${local(retry_at)}`)
  })

  it('never offers a superseded regular slot or an expired one-time slot as next', async () => {
    schedules.list = [{ ...row, retry_at, next_run: retry_at }]
    await flush()
    expect(view.root.textContent()).toContain('Regular runs wait for the retry.')
    for (const timing of [{ one_time: true, run_at: row.next_run }, { trigger: { event: 'push' } }]) {
      schedules.list = [{ ...row, cron: null, ...timing, retry_at }]
      await flush()
      expect(view.root.textContent()).toContain(`Next retry: ${new Date(retry_at).toLocaleString()}`)
      expect(view.root.textContent()).not.toMatch(/Regular slot:|It runs next/)
    }
  })

  it('shows ended only after the last run settles without a retry, and never promises paused or running retries', async () => {
    for (const [fields, label] of [[{}, 'Ended'], [{ retry_at }, 'Next retry:'], [{ retry_at, paused: true }, 'Paused'],
      [{ retry_at, run_started_at: retry_at }, 'Run in progress.']] as const) {
      schedules.list = [{ ...row, next_run: null, ...fields }]
      await flush()
      const text = view.root.textContent()
      expect(text).toContain(label)
      expect(text.includes('Ended')).toBe(label === 'Ended')
      expect(text.includes('Next retry:')).toBe(label === 'Next retry:')
      if (label === 'Ended') expect(view.root.findAll(h => h.props['aria-label'] === 'Pause schedule Report')).toHaveLength(0)
      if (label === 'Paused') expect(text).toContain('Suspended retry:')
    }
  })
})
