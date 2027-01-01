import type { ToolEntry } from './store'

// Name-only receipts (including old history) must not pretend to know the arguments or outcome.
const labels = new Map(Object.entries({
  run_command: 'Run a shell command', run_command_multi: 'Run a command on multiple hosts',
  run_script: 'Run a script', apply_patch: 'Edit project files', read_file: 'Read a file',
  generate_file: 'Create a file', post_file: 'Share a file', manage_process: 'Manage a background process',
  get_tool_output: 'Read more output', validate_action: 'Verify the change', http_probe: 'Check an endpoint',
  search_history: 'Search conversations', search_audit: 'Search the audit log', search_knowledge: 'Look up documentation',
  web_search: 'Search the web', fetch_url: 'Fetch a page', browser_read_page: 'Read a webpage',
  browser_read_table: 'Read a table', browser_screenshot: 'Capture a webpage', browser_evaluate: 'Run a browser check',
  browser_click: 'Click a page element', browser_fill: 'Fill a field', parse_time: 'Convert a time',
  analyze_image: 'Inspect an image', analyze_pdf: 'Read a PDF', analyze_audio: 'Listen to a recording',
  generate_image: 'Generate an image', generate_audio: 'Generate audio', list_schedules: 'Review scheduled tasks',
  schedule_task: 'Schedule a task', delegate_task: 'Delegate work', spawn_agent: 'Start a helper agent',
  wait_for_agents: 'Wait for agents', get_agent_results: 'Collect agent results', memory_manage: 'Manage memory',
  manage_list: 'Manage a list', email_read: 'Read mail', email_send: 'Send mail', invoke_skill: 'Run a skill'
}))

export function toolLabel(entry: Pick<ToolEntry, 'tool' | 'summary'>): string {
  const text = entry.summary?.trim().replace(/\s+/g, ' ')
  if (text && text !== entry.tool) return text
  const name = (entry.tool ?? '').replace(/^mcp_/, '').replace(/[_-]+/g, ' ')
  return labels.get(entry.tool) ?? (name.includes(' ') ? name.charAt(0).toUpperCase() + name.slice(1) : 'Call a tool')
}
