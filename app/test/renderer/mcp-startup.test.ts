import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { McpServer, McpStatus } from '../../src/shared/api'
import { flush, mount, type Mounted } from './component-host'

const ok = (result: McpStatus) => ({ ok: true as const, result })
function row(state: string, name = 'docs'): McpServer {
  return {
    name, state, enabled: true, transport: 'stdio', header_keys: [], env_keys: [], url_display: null,
    discovered_count: 0, published_count: 0, excluded_count: 0, published_tools: [],
    last_error: '', blocked_reason: '', last_refresh_age_seconds: null, stderr_tail: ''
  }
}
function starting(id: string, elapsed: number, name = 'docs'): McpServer {
  return { ...row('connecting', name), startup_id: id, startup_elapsed_ms: elapsed }
}
function status(...servers: McpServer[]): McpStatus {
  return {
    revision: 'r1', enabled: true, servers, server_count: servers.length, enabled_server_count: servers.length,
    connected_count: servers.filter((server) => server.state === 'connected').length,
    published_tool_count: 0, max_published_tools_per_server: 10, max_published_tools_global: 50
  }
}

let page: Mounted | undefined
const api = {
  mcpStatus: vi.fn(), mcpCancelStart: vi.fn(), mcpReconnect: vi.fn(), mcpSave: vi.fn(),
  mcpSetEnabled: vi.fn(), mcpSetGlobalEnabled: vi.fn(), mcpTools: vi.fn(), mcpSetLimits: vi.fn()
}
beforeEach(() => {
  vi.resetModules()
  vi.resetAllMocks()
  vi.useFakeTimers()
  vi.stubGlobal('window', { odin: api })
  vi.stubGlobal('document', { activeElement: null })
})
afterEach(() => {
  page?.unmount()
  page = undefined
  vi.useRealTimers()
  vi.unstubAllGlobals()
})
async function open(initial: McpStatus) {
  api.mcpStatus.mockResolvedValue(ok(initial))
  page = mount((await import('../../src/renderer/src/views/settings/Mcp.vue')).default)
  await flush()
  return page.root
}

describe('MCP startup in Settings', () => {
  it('updates expanded tools after discovery and binds plain limits at the Save click', async () => {
    const root = await open(status(starting('start', 0)))
    root.findAll((node) => node.props.id === 'mcp-limit-server')[0]!.type('17')
    api.mcpTools.mockResolvedValueOnce({ ok: true, result: { tools: [] } })
    root.named('More actions for docs').fire('click')
    await flush()
    root.named('Tools for docs').fire('click')
    await flush()
    api.mcpTools.mockResolvedValue({ ok: true, result: { tools: [{ original_name: 'lookup', published: true, published_name: 'mcp_docs_lookup' }] } })
    api.mcpStatus.mockResolvedValue(ok({ ...status(row('connected')), revision: 'r2' }))
    await vi.advanceTimersByTimeAsync(1000)
    expect(root.textContent()).toContain('lookup')
    api.mcpSetLimits.mockResolvedValue(ok({ ...status(row('connected')), revision: 'r3', max_published_tools_per_server: 17 }))
    root.button('Save limits').fire('click')
    await flush()
    expect(api.mcpSetLimits).toHaveBeenCalledExactlyOnceWith({ max_published_tools_per_server: 17, expected_revision: 'r2' })
    expect(root.textContent()).toContain('Saved.')
  })

  it('shows the first launch after Add, cancels well past 20s and reconnects without disabling or resaving', async () => {
    const root = await open(status())
    const launched = { ...status(starting('first', 0)), revision: 'r2' }
    api.mcpSave.mockResolvedValue(ok(launched))
    root.button('Add server').fire('click')
    await flush()
    const inputs = root.find('dialog')!.findAll((node) => node.tag === 'input')
    inputs[0]!.type('docs')
    inputs[1]!.type('uvx')
    root.named('Add server (MCP)').fire('click')
    await flush()
    expect(api.mcpSave).toHaveBeenCalledExactlyOnceWith({ name: 'docs', transport: 'stdio', command: 'uvx', expected_revision: 'r1' })
    expect(root.find('dialog')).toBeUndefined()
    expect(root.textContent()).toContain('Starting…')
    expect(root.textContent()).toContain('download')
    expect(root.textContent()).toContain('0s elapsed')

    let release!: (answer: ReturnType<typeof ok>) => void
    api.mcpStatus.mockImplementationOnce(() => new Promise((resolve) => { release = resolve }))
    await vi.advanceTimersByTimeAsync(45_000)
    expect(api.mcpStatus).toHaveBeenCalledTimes(2) // initial load and one held poll
    expect(root.textContent()).toContain('45s elapsed')
    api.mcpCancelStart.mockResolvedValue(ok({ ...status(row('cancelled')), revision: 'r2' }))
    root.named('Cancel start for docs').fire('click')
    await flush()
    expect(api.mcpCancelStart).toHaveBeenCalledExactlyOnceWith({ name: 'docs', startup_id: 'first' })
    release(ok(launched))
    await flush()
    expect(root.textContent()).toContain('More → Reconnect')
    expect(root.findAll((node) => node.props.role === 'timer')).toHaveLength(0)
    expect(api.mcpSetEnabled).not.toHaveBeenCalled()
    expect(api.mcpSetGlobalEnabled).not.toHaveBeenCalled()
    api.mcpReconnect.mockResolvedValue(ok({ ...status(starting('second', 250)), revision: 'r2' }))
    root.named('More actions for docs').fire('click')
    await flush()
    root.named('Reconnect docs').fire('click')
    await flush()
    expect(api.mcpReconnect).toHaveBeenCalledExactlyOnceWith({ name: 'docs', expected_revision: 'r2' })
    expect(root.textContent()).toContain('0s elapsed')
    expect(root.textContent()).not.toContain('Now cancelled.')
    api.mcpStatus.mockResolvedValue(ok({ ...status(row('connected')), revision: 'r2' }))
    await vi.advanceTimersByTimeAsync(5000)
    expect(root.textContent()).toContain('1 of 1 servers connected')
    expect(root.textContent()).not.toContain('connecting')
    expect(root.textContent()).not.toContain('elapsed')
    expect(api.mcpStatus).toHaveBeenCalledTimes(3)
    expect(api.mcpSave).toHaveBeenCalledTimes(1)
  })

  it('uses one poll for multiple boot-time launches, resets on replacement and drops the old button', async () => {
    const remote = { ...starting('net', 3200, 'remote'), transport: 'http' as const }
    const root = await open(status(starting('old', 29_900), remote))
    const timers = () => root.findAll((node) => node.props.role === 'timer').map((node) => node.textContent())
    expect(timers()).toEqual(['29s elapsed', '3s elapsed'])
    expect(root.textContent().match(/download/g)).toHaveLength(1)
    const old = root.named('Cancel start for docs')
    api.mcpStatus.mockResolvedValueOnce(ok(status(starting('new', 0), remote)))
    await vi.advanceTimersByTimeAsync(1000)
    expect(timers()).toEqual(['0s elapsed', '4s elapsed'])
    expect(api.mcpStatus).toHaveBeenCalledTimes(2)
    old.fire('click')
    expect(api.mcpCancelStart).not.toHaveBeenCalled()
    api.mcpCancelStart.mockResolvedValue(ok(status(row('cancelled'), remote)))
    root.named('Cancel start for docs').fire('click')
    await flush()
    expect(api.mcpCancelStart).toHaveBeenCalledExactlyOnceWith({ name: 'docs', startup_id: 'new' })
    expect(timers()).toEqual(['4s elapsed'])
    page!.unmount()
    page = undefined
    await vi.advanceTimersByTimeAsync(5000)
    expect(api.mcpStatus).toHaveBeenCalledTimes(2)
  })

  it('refreshes after a stale cancel without cancelling the new attempt or hiding its eventual error', async () => {
    const root = await open(status(starting('first', 59_000)))
    api.mcpCancelStart.mockResolvedValue({ ok: false, error: { code: 'stale_binding', message: 'This MCP start is no longer active' } })
    api.mcpStatus.mockResolvedValueOnce(ok(status(starting('next', 500))))
    root.named('Cancel start for docs').fire('click')
    await flush()
    expect(root.textContent()).toContain('This MCP start is no longer active')
    expect(root.textContent()).toContain('0s elapsed')
    expect(root.named('Cancel start for docs').props.disabled).toBeFalsy()
    api.mcpStatus.mockResolvedValue(ok(status({ ...row('error'), last_error: 'connect timed out' })))
    await vi.advanceTimersByTimeAsync(3000)
    expect(root.textContent()).toContain('connect timed out')
    expect(root.textContent()).not.toContain('Starting…')
    expect(api.mcpCancelStart).toHaveBeenCalledExactlyOnceWith({ name: 'docs', startup_id: 'first' })
    expect(api.mcpStatus).toHaveBeenCalledTimes(3)
  })

  it('retains the per-server lock until a late cancellation receipt arrives', async () => {
    const root = await open(status(starting('attempt', 1234)))
    api.mcpCancelStart.mockResolvedValue({ ok: false, error: {
      code: 'no_receipt', message: 'Pending', disposition: 'outcome_unknown', command_id: 'cancel-once'
    } })
    const cancel = root.named('Cancel start for docs')
    cancel.fire('click')
    await flush()
    expect(cancel.props.disabled).toBe(true)
    expect(root.textContent()).toContain('Waiting for Odin to confirm')
    cancel.fire('click')
    expect(api.mcpCancelStart).toHaveBeenCalledTimes(1)
    const { applyReceipt } = await import('../../src/renderer/src/store')
    applyReceipt({ id: 'cancel-once', settled: ok(status(row('cancelled'))) })
    await flush()
    expect(root.textContent()).toContain('More → Reconnect')
    expect(root.named('Reconnect docs').props.disabled).toBeFalsy()
  })

  it('follows a pending retry at a lower rate until it starts and connects', async () => {
    const retry = { ...row('error'), retry_pending: true, last_error: 'connect timed out' }
    const root = await open(status(retry))
    await vi.advanceTimersByTimeAsync(4900)
    expect(api.mcpStatus).toHaveBeenCalledTimes(1)
    expect(root.textContent()).not.toContain('elapsed')
    api.mcpStatus.mockResolvedValueOnce(ok(status(starting('retry', 2000))))
    await vi.advanceTimersByTimeAsync(100)
    expect(root.textContent()).toContain('2s elapsed')
    expect(root.named('Cancel start for docs').props.disabled).toBeFalsy()
    api.mcpStatus.mockResolvedValue(ok(status(row('connected'))))
    await vi.advanceTimersByTimeAsync(1000)
    expect(root.textContent()).toContain('1 of 1 servers connected')
    await vi.advanceTimersByTimeAsync(10_000)
    expect(api.mcpStatus).toHaveBeenCalledTimes(3)
  })

  it('does not silently rebind an open edit to another client’s revision during a startup poll', async () => {
    const root = await open(status(row('connected'), starting('first', 1200, 'other')))
    root.named('Edit docs').fire('click')
    await flush()
    const executable = root.find('dialog')!.find('input')!
    executable.type('uvx')
    api.mcpStatus.mockResolvedValue(ok({ ...status(row('connected'), row('connected', 'other')), revision: 'r2' }))
    await vi.advanceTimersByTimeAsync(1000)
    api.mcpSave.mockResolvedValueOnce({ ok: false, error: { code: 'stale_binding', message: 'Settings changed' } })
    root.named('Save MCP server docs').fire('click')
    await flush()
    expect(api.mcpSave).toHaveBeenCalledExactlyOnceWith({ name: 'docs', transport: 'stdio', command: 'uvx', expected_revision: 'r1' })
    expect(root.find('dialog')!.textContent()).toContain('Settings changed')
    expect(executable.value).toBe('uvx')
    api.mcpSave.mockResolvedValue(ok({ ...status(row('connected')), revision: 'r3' }))
    root.named('Save MCP server docs').fire('click')
    await flush()
    expect(api.mcpSave).toHaveBeenLastCalledWith({ name: 'docs', transport: 'stdio', command: 'uvx', expected_revision: 'r2' })
    expect(root.find('dialog')).toBeUndefined()
  })
})
