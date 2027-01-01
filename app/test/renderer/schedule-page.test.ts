// The Schedules page: what each button asks Odin for, past runs, and every kind of schedule the form can save.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Result, ScheduleRow, ScheduleRun } from '../../src/shared/api'
import { flush, mount, type Host, type Mounted } from './component-host'

const ok = <T>(result: T): Result<T> => ({ ok: true, result })
const ROW = { id: 's1', description: 'Disk report', action: 'reminder', channel_id: 'c1', cron: '0 9 * * *', timezone: 'UTC', message: 'Check disks', paused: false,
  next_run: '2027-01-02T09:00:00+00:00' } as ScheduleRow
let view: Mounted
let rows: ScheduleRow[]
let dialog: typeof import('../../src/renderer/src/dialog')['dialog']
const save = vi.fn(async (params: Record<string, unknown>) => ok({ ...ROW, ...params }))
const reset = vi.fn(async (_params: unknown) => ok(ROW)), remove = vi.fn(async (_params: unknown) => ok({ status: 'deleted' }))
const history = vi.fn(async (_params: unknown) => ok([
  { timestamp: '2027-01-01T09:00:00+00:00', status: 'success', duration_ms: 1234 },
  { timestamp: '2026-12-31T09:00:00+00:00', status: 'failure', duration_ms: 50, error: 'Exit 1' }] as ScheduleRun[]))

beforeEach(async () => {
  vi.resetModules()
  rows = [ROW]
  const unavailable = async () => ({ ok: false, error: { code: 'offline', message: 'Not here', disposition: 'not_dispatched' } })
  const known: Record<string, unknown> = { schedulesList: async () => ok(rows), schedulesSave: save, schedulesResetFailures: reset, schedulesDelete: remove,
    schedulesHistory: history, schedulesValidateCron: async () => ok({ next_runs: [] }) }
  vi.stubGlobal('window', { odin: new Proxy({}, { get: (_, name) => known[String(name)] ?? unavailable }) })
  vi.stubGlobal('document', { activeElement: null })
  ;({ dialog } = await import('../../src/renderer/src/dialog'))
  const { state } = await import('../../src/renderer/src/store')
  state.conversations = [{ id: 'c1', title: 'Server care', rev: 1, parent_id: null, unread: 0, archived: false, updated_at: '' }]
  view = mount((await import('../../src/renderer/src/views/settings/Work.vue')).default)
  await flush()
})
afterEach(() => { view.unmount(); vi.unstubAllGlobals(); for (const call of [save, reset, remove, history]) call.mockClear() })

async function list(...next: ScheduleRow[]): Promise<void> { rows = next; view.root.named('Refresh schedules').fire('click'); await flush() }
const press = async (label: string): Promise<void> => { view.root.named(label).fire('click'); await flush() }
/** The control inside the label that starts with these words. */
function control(label: string): Host {
  const found = view.root.findAll((node) => node.tag === 'label' && node.textContent().trim().startsWith(label))
  expect(found, label).toHaveLength(1)
  return found[0]!.findAll((node) => ['input', 'textarea', 'select'].includes(node.tag))[0]!
}
const pick = (label: string, value: string): void => { const select = control(label); select.choose(select.options.findIndex((option) => option.props.value === value)) }
/** Opens a new schedule's form and fills in what every kind needs. */
async function create(action: string): Promise<void> {
  view.root.button('New schedule').fire('click'); await flush()
  pick('It', action); await flush()
  control('Description').type('Nightly')
  pick('Reports in', 'c1')
  await flush()
}
const sent = (): Record<string, unknown> => save.mock.calls.at(-1)![0]
async function submit(): Promise<void> { view.root.button('Create').fire('click'); await flush() }

describe('a schedule in the list', () => {
  it('pauses, resumes and clears failures', async () => {
    await press('Pause schedule Disk report')
    expect(sent()).toEqual({ id: 's1', paused: true })
    await list({ ...ROW, paused: true, consecutive_failures: 2, last_error: 'No answer from the disk' })
    expect(view.root.textContent()).toContain('Failing ×2')
    expect(view.root.textContent()).toContain('No answer from the disk')
    await press('Resume schedule Disk report')
    expect(sent()).toEqual({ id: 's1', paused: false })
    await press('Reset failures for schedule Disk report')
    expect(reset).toHaveBeenCalledExactlyOnceWith({ id: 's1' })
    expect(view.root.textContent()).toContain('Failures cleared, and pending retries cancelled.')
  })

  it('is deleted only after a yes', async () => {
    await press('Delete schedule Disk report…')
    expect(dialog.current).toMatchObject({ title: 'Delete this schedule?', danger: true, confirmLabel: 'Delete' })
    dialog.current!.resolve(null); await flush()
    expect(remove).not.toHaveBeenCalled()
    await press('Delete schedule Disk report…')
    dialog.current!.resolve(true); await flush()
    expect(remove).toHaveBeenCalledExactlyOnceWith({ id: 's1' })
  })

  it('shows its past runs with what went wrong, and folds them again', async () => {
    await press('Runs for schedule Disk report')
    expect(history).toHaveBeenCalledExactlyOnceWith({ id: 's1', limit: 20 })
    const runs = view.root.findAll((node) => node.tag === 'tr').map((node) => node.textContent())
    expect(runs).toHaveLength(2)
    expect(runs[0]).toContain('1.2 s')
    expect(runs[1]).toMatch(/0\.1 s.*Exit 1/)
    await press('Hide runs for schedule Disk report')
    expect(view.root.find('tr')).toBeUndefined()
  })

  it('takes a schedule that can no longer run straight to choosing a new time', async () => {
    await list({ ...ROW, cron: undefined, run_at: '2026-12-01T09:00:00+00:00', inert_reason: 'Its time passed while it was paused.' } as unknown as ScheduleRow)
    expect(view.root.textContent()).toContain('Its time passed while it was paused.')
    await press('Set a new time for schedule Disk report')
    expect(view.root.find('dialog')!.props['aria-label']).toBe('Edit schedule Disk report')
    expect(control('At, on this computer').value).toBe('')
    view.root.find('dialog')!.fire(Object.keys(view.root.find('dialog')!.props).includes('onCancelPrevent') ? 'cancelPrevent' : 'cancel', { preventDefault: vi.fn() }); await flush()
    expect(view.root.find('dialog')).toBeUndefined()
  })
})

describe('the schedule form', () => {
  it('saves a check with its input, report style and retries', async () => {
    await create('check')
    control('Cron').type('0 2 * * *')
    control('Tool').type('run_command')
    control('Its input, as JSON').type('{"command": "uptime"}')
    pick('Report as', 'paginated_embed_v1')
    control('Retries').type('2')
    control('seconds between').type('30')
    await submit()
    expect(sent()).toMatchObject({ action: 'check', description: 'Nightly', channel_id: 'c1', cron: '0 2 * * *', tool_name: 'run_command',
      tool_input: { command: 'uptime' }, report_format: 'paginated_embed_v1', max_retries: 2, retry_backoff_seconds: 30 })
    expect(view.root.find('dialog')).toBeUndefined()
  })

  it('saves a workflow for a webhook trigger', async () => {
    await create('workflow')
    view.root.findAll((node) => node.props['data-testid'] === 'schedule-timing-trigger')[0]!.fire('change'); await flush()
    pick('Trigger source', 'github')
    control('Trigger event').type('push')
    control('Repository filter').type('odin')
    control('Steps, as JSON').type('[{"tool_name": "run_command", "tool_input": {"command": "uptime"}}]')
    await submit()
    expect(sent()).toMatchObject({ action: 'workflow', trigger: { source: 'github', event: 'push', repo: 'odin' },
      steps: [{ tool_name: 'run_command', tool_input: { command: 'uptime' } }] })
    expect(sent()).not.toHaveProperty('cron')
  })

  it('saves a call to a URL', async () => {
    await create('webhook')
    control('Cron').type('0 2 * * *')
    control('URL').type('https://example.com/hook')
    pick('Method', 'PUT')
    control('Headers, as JSON').type('{"X-Kind": "backup"}')
    control('Body').type('done')
    control('Expected statuses').type('200, 204')
    await submit()
    expect(sent()).toMatchObject({ action: 'webhook', webhook_config: { url: 'https://example.com/hook', method: 'PUT', headers: { 'X-Kind': 'backup' }, body: 'done', expected_status_codes: [200, 204] } })
  })

  it('asks which of two equal clock times is meant, and refuses one the clocks skip', async () => {
    const zone = process.env.TZ
    process.env.TZ = 'America/New_York'
    try {
      await create('reminder')
      view.root.findAll((node) => node.props.type === 'radio' && node.props.value === 'once')[0]!.fire('change'); await flush()
      control('Message').type('Turn the clocks')
      control('At, on this computer').type('2027-03-14T02:30'); await flush()
      expect(view.root.textContent()).toContain("That time doesn't exist here: the clocks skip it.")
      control('At, on this computer').type('2027-11-07T01:30'); await flush()
      await submit()
      expect(save).not.toHaveBeenCalled()
      const which = control('That time happens twice here')
      expect(which.props['aria-invalid']).toBe('true')
      which.fire('change', { target: { value: '1' } }); await flush()
      await submit()
      expect(new Date(String(sent().run_at)).toISOString()).toBe('2027-11-07T06:30:00.000Z') // the second one, in winter time
      expect(sent().message).toBe('Turn the clocks')
    } finally { if (zone === undefined) delete process.env.TZ; else process.env.TZ = zone }
  })
})
