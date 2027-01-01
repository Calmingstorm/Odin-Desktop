import type { ActivityItem } from './chat-timeline'
import type { ToolEntry } from './store'
import { toolLabel } from './tool-label'

export type Run = { kind: 'run'; id: string; tool: string; calls: ToolEntry[] }
type Group = Run | Extract<ActivityItem, { kind: 'update' }>

/** Local to a single activity turn. Neither result order nor completion splits a run. */
export function groupActivity(items: readonly ActivityItem[]): Group[] {
  const groups: Group[] = []
  for (const item of items) {
    if (item.kind === 'update') { groups.push(item); continue }
    const last = groups.at(-1), call = item.call
    if (last?.kind === 'run' && last.tool === call.tool) last.calls.push(call)
    else groups.push({ kind: 'run', id: call.invocation_id, tool: call.tool, calls: [call] })
  }
  return groups
}

// Only already-public labels, never an arguments or output read. Multiple ranges in
// one file count as multiple calls even though its name is only listed once.
const verbs = new Map([['read_file', 'Read'], ['generate_file', 'Create'], ['post_file', 'Share']])
export function groupLabel(run: Run): string {
  const verb = verbs.get(run.tool)
  const labels = run.calls.map(toolLabel)
  if (verb) {
    const names = labels.map(label => label.replace(/ from line \d+$/, ''))
      .filter(label => label.startsWith(`${verb} `) && label.includes('.'))
      .map(label => label.slice(verb.length + 1))
    if (names.length === labels.length) {
      const unique = [...new Set(names)]
      return `${verb} ${unique.slice(0, 3).join(', ')}${unique.length > 3 ? ` +${unique.length - 3} more` : ''}`
    }
  }
  const unique = [...new Set(labels)]
  return unique.slice(0, 2).join(' · ') + (unique.length > 2 ? ` +${unique.length - 2} more` : '')
}

export function groupStatus(run: Run, live: boolean): string {
  const failures = run.calls.filter(e => e.outcome === 'failure').length
  const unknown = run.calls.filter(e => e.outcome === 'unknown').length
  const waiting = run.calls.filter(e => !e.outcome).length
  return [failures && `${failures} failed`, unknown && `${unknown} uncertain`,
    waiting && `${waiting} ${live ? 'running' : 'stopped'}`].filter(Boolean).join(' · ')
}

const nouns = new Map([
  ['run_command', 'command'], ['run_command_multi', 'multi-host command'], ['run_script', 'script'],
  ['web_search', 'web search'], ['search_history', 'chat search'], ['search_knowledge', 'documentation search'],
  ['fetch_url', 'page fetch'], ['browser_read_page', 'page read'], ['browser_screenshot', 'screenshot'],
  ['generate_file', 'file creation'], ['post_file', 'file share'], ['get_tool_output', 'output read'],
  ['manage_process', 'process action'], ['validate_action', 'validation'], ['spawn_agent', 'agent launch'],
  ['browser_evaluate', 'browser check'], ['http_probe', 'endpoint check'], ['search_audit', 'audit search'],
  ['analyze_image', 'image inspection'], ['analyze_pdf', 'PDF read'], ['analyze_audio', 'audio inspection'],
  ['generate_image', 'image request'], ['generate_audio', 'audio request'], ['memory_manage', 'memory action'],
  ['manage_list', 'list action'], ['list_schedules', 'schedule check'], ['schedule_task', 'scheduling action'],
  ['wait_for_agents', 'agent wait'], ['get_agent_results', 'agent result read'], ['send_to_agent', 'agent message'],
  ['list_agents', 'agent check'], ['kill_agent', 'agent stop'], ['report_to_parent', 'agent report'],
  ['delegate_task', 'task delegation'], ['list_tasks', 'task check'], ['cancel_task', 'task cancellation'],
  ['start_loop', 'loop start'], ['stop_loop', 'loop stop'], ['list_loops', 'loop check'],
  ['update_schedule', 'schedule change'], ['delete_schedule', 'schedule deletion'], ['parse_time', 'time conversion'],
  ['browser_read_table', 'table read'], ['browser_click', 'browser click'], ['browser_fill', 'form entry'],
  ['read_conversation', 'chat read'], ['audio_library', 'audio library action'],
  ['email_list_recent', 'inbox check'], ['email_search', 'email search'], ['email_read', 'email read'], ['email_send', 'email send'],
  ['ingest_document', 'document import'], ['bulk_ingest_knowledge', 'bulk import'],
  ['list_knowledge', 'documentation check'], ['delete_knowledge', 'document removal'],
  ['invoke_skill', 'skill call'], ['list_skills', 'skill list check'], ['skill_status', 'skill status check'],
  ['install_skill', 'skill installation'], ['export_skill', 'skill export'], ['create_skill', 'skill creation'],
  ['edit_skill', 'skill edit'], ['delete_skill', 'skill deletion'], ['enable_skill', 'skill activation'], ['disable_skill', 'skill deactivation'],
  ['computer_session', 'computer session action'], ['computer_observe', 'screen observation'], ['computer_act', 'computer action']
])
function amount(n: number, noun: string): string {
  if (n !== 1 && noun.endsWith('y')) return `${n} ${noun.slice(0, -1)}ies`
  return `${n} ${noun}${n === 1 ? '' : noun.endsWith('ch') ? 'es' : 's'}`
}

/** Count attempts separately from successful file operations. A file read twice is
 * two reads, not two distinct files. A multi-file patch is one call, not one file. */
export function activitySummary(entries: ToolEntry[], updates: number): string {
  const counts = new Map<string, number>()
  const reads = new Set<string>()
  let patches = 0, waits = 0
  for (const entry of entries) {
    let noun = nouns.get(entry.tool) ?? 'other action'
    if (entry.tool === 'wait_for_agents' && entry.outcome === 'success') waits++
    if (entry.tool === 'read_file') {
      noun = 'file read'
      if (entry.outcome === 'success') reads.add(toolLabel(entry).replace(/ from line \d+$/, ''))
    }
    if (entry.tool === 'apply_patch') {
      const size = Number(/^Patch (\d+) files?$/.exec(toolLabel(entry))?.[1])
      if (entry.outcome === 'success' && size > 0) {
        patches++
        counts.set('patched', (counts.get('patched') ?? 0) + size)
        continue
      }
      noun = 'patch operation'
    }
    counts.set(noun, (counts.get(noun) ?? 0) + 1)
  }
  const parts: string[] = []
  let rest = 0
  const priority = (noun: string) => noun === 'file read' ? 0 : noun === 'patched' ? 1 : 2
  for (const [noun, n] of [...counts].sort(([a], [b]) => priority(a) - priority(b))) {
    if (parts.length === 3) { rest += noun === 'patched' ? patches : n; continue }
    if (noun === 'other action' && entries.length === 1) parts.push(toolLabel(entries[0]!))
    else if (noun === 'agent wait' && waits === n) parts.push(n === 1 ? 'Waited for agents' : `Waited for agents ${n} times`)
    else if (noun === 'patched') parts.push(patches === 1 ? `Patched ${amount(n, 'file')}` : amount(n, 'file edit'))
    else if (noun === 'file read' && reads.size === n) {
      parts.push(`Read ${amount(n, 'file')}`)
    } else parts.push(amount(n, noun))
  }
  if (rest) parts.push(`+${rest} more`)
  if (updates) parts.push(amount(updates, 'update'))
  return parts.join(' · ')
}
