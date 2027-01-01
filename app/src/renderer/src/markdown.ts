// Renders committed message text. HTML in messages is never interpreted (markdown-it `html: false`), and the result
// is sanitized again before display. Links open in the user's browser, never inside the app.
import DOMPurify from 'dompurify'
import hljs from 'highlight.js/lib/common'
import MarkdownIt from 'markdown-it'

/** Larger code blocks are shown unhighlighted, which keeps highlighting any one block to tens of milliseconds. */
export const HIGHLIGHT_MAX_CHARS = 100_000

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
  highlight: (code, language) => {
    if (language && code.length <= HIGHLIGHT_MAX_CHARS && hljs.getLanguage(language)) {
      try {
        return hljs.highlight(code, { language, ignoreIllegals: true }).value
      } catch {
        /* fall back to plain, escaped code */
      }
    }
    return ''
  }
})

const defaultLinkOpen =
  md.renderer.rules.link_open ?? ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))

md.renderer.rules.link_open = (tokens, idx, options, env, self) => {
  const token = tokens[idx]
  if (token) {
    token.attrSet('target', '_blank')
    token.attrSet('rel', 'noopener noreferrer')
  }
  return defaultLinkOpen(tokens, idx, options, env, self)
}

// Images in message text render as links: the window loads nothing remote. Files Odin produced arrive as artifacts.
md.renderer.rules.image = (tokens, idx, options, env, self) => {
  const token = tokens[idx]
  const src = String(token?.attrGet('src') ?? '')
  const label = self.renderInlineAsText(token?.children ?? [], options, env) || src
  return `<a href="${md.utils.escapeHtml(src)}" target="_blank" rel="noopener noreferrer">${md.utils.escapeHtml(label)}</a>`
}

// Only these fixed drawings and labels are trusted. Message text never supplies SVG or a button action.
const shapes = {
  copy: '<rect x="8" y="8" width="13" height="13" rx="2.5"/><path d="M16 5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2"/>',
  wrap: '<path d="M3 5h18M3 11h14a4 4 0 0 1 0 8h-4m3-3-3 3 3 3M3 17h5"/>',
  lines: '<path d="M10 6h11M10 12h11M10 18h11M3 4h1v5M3 15c0-2 3-2 3 0 0 1-3 2-3 4h3"/>',
  expand: '<path d="M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5"/>',
  close: '<path d="m6 6 12 12M6 18 18 6"/>',
  note: '<circle cx="12" cy="12" r="9.25"/><path d="M12 11v5m0-9v.3"/>',
  tip: '<path d="M9 17c0-3-4-3-4-8a7 7 0 1 1 14 0c0 5-4 5-4 8ZM10 21h4"/>',
  warning: '<path d="M10 5 2 19q-1 2 2 2h16q3 0 2-2L14 5q-2-4-4 0ZM12 10v4m0 3v.2"/>',
  done: '<circle cx="12" cy="12" r="9"/><path d="m8 12 2.8 2.8 5-5.3"/>',
  todo: '<circle cx="12" cy="12" r="9"/>'
}
function icon(key: keyof typeof shapes): string {
  return `<svg viewBox="0 0 24 24" aria-hidden="true">${shapes[key]}</svg>`
}

// Recognize syntax only at the start of the first paragraph. Don't search rendered HTML or
// reinterpret escaped markers, links, nested quotes or literal code as tasks or callouts.
md.core.ruler.push('reading-markers', ({ tokens }) => {
  tokens.forEach((start, i) => {
    if (start.type !== 'blockquote_open' && start.type !== 'list_item_open') return
    const inline = tokens[i + 2]
    if (tokens[i + 1]?.type !== 'paragraph_open' || inline?.type !== 'inline') return
    const parts = inline.children
    const first = parts?.[0]
    if (!parts || first?.type !== 'text') return
    if (start.type === 'list_item_open') {
      const marker = /^\[([ xX])\][ \t]+/.exec(inline.content)
      if (!marker || !first.content.startsWith(marker[0])) return
      first.content = first.content.slice(marker[0].length)
      start.attrSet('class', marker[1] === ' ' ? 'task todo' : 'task done')
      return
    }
    const marker = /^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*(?:\n|$)/i.exec(inline.content)
    if (!marker || first.content.trim() !== marker[0].trim()) return
    const kind = marker[1]!.toLowerCase()
    start.attrSet('class', `callout ${kind}`)
    parts.shift()
    if (parts[0]?.type === 'softbreak' || parts[0]?.type === 'hardbreak') parts.shift()
    if (!parts.length) tokens[i + 1]!.hidden = tokens[i + 3]!.hidden = true
  })
})
md.renderer.rules.blockquote_open = (tokens, idx, options, _env, self) => {
  const open = self.renderToken(tokens, idx, options)
  const kind = String(tokens[idx]?.attrGet('class') ?? '').split(' ')[1]
  if (!kind) return open
  const mark = kind === 'tip' ? 'tip' : kind === 'warning' || kind === 'caution' ? 'warning' : 'note'
  return `${open}<div class="callout-label">${icon(mark)}${kind[0]!.toUpperCase() + kind.slice(1)}</div>`
}
md.renderer.rules.list_item_open = (tokens, idx, options, _env, self) => {
  const open = self.renderToken(tokens, idx, options)
  const kind = tokens[idx]?.attrGet('class')
  if (!kind) return open
  const done = kind === 'task done'
  return `${open}<span class="task-icon" role="img" aria-label="${done ? 'Completed' : 'Incomplete'}">${icon(done ? 'done' : 'todo')}</span>`
}

md.renderer.rules.table_open = () => '<div class="table-wrap"><button type="button" class="copy-table" aria-label="Copy table" title="Copy as tab-separated text">' +
  icon('copy') + '<span>Copy table</span></button><div class="table-scroll"><table>\n'
md.renderer.rules.table_close = () => '</table></div></div>\n'

function control(action: 'copy' | 'lines' | 'wrap' | 'expand' | 'close', label: string, pressed?: boolean): string {
  const state = pressed === undefined ? '' : ` aria-pressed="${pressed}"`
  return `<button type="button" class="code-${action}" title="${label}" aria-label="${label}"${state}>${icon(action)}</button>`
}

function codeTitle(info: string): string {
  // Support e.g. ```ts filename="Message List.vue". A label, never a link or filesystem lookup.
  const [language = 'Text', meta = ''] = info.trim().split(/\s+(.*)/s, 2)
  const file = /^(?:(?:file(?:name)?|title)=)?(?:"([^"\n]+)"|'([^'\n]+)'|([^\s"']+))$/.exec(meta)
  const name = file && (file[1] || file[2] || file[3])
  const label = md.utils.escapeHtml(hljs.getLanguage(language)?.name || language || 'Text')
  return name ? `<b>${md.utils.escapeHtml(name)}</b><small>${label}</small>` : `<b>${label}</b>`
}

for (const rule of ['fence', 'code_block'] as const) {
  const original =
    md.renderer.rules[rule] ?? ((tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options))
  md.renderer.rules[rule] = (tokens, idx, options, env, self) => {
    const title = codeTitle(tokens[idx]?.info ?? '')
    const tools = control('lines', 'Line numbers', false) + control('wrap', 'Wrap lines', true) +
      control('copy', 'Copy code') + control('expand', 'Expand code') + control('close', 'Close expanded code')
    return `<div class="code-block"><div class="code-bar"><span class="code-title">${title}</span>${tools}</div>` +
      `<span class="copy-status" role="status"></span>${original(tokens, idx, options, env, self)}</div>`
  }
}

/** The HTML markdown-it produces, before sanitizing. Exported for tests. */
export function renderHtml(text: string): string {
  return md.render(text)
}

export function renderMarkdown(text: string): string {
  return DOMPurify.sanitize(renderHtml(text), {
    ALLOWED_URI_REGEXP: /^(?:https?:|mailto:)/i,
    // The strict link filter also drops numeric attributes by default. Allow only non-URL
    // geometry for our fixed icons, button type and ordered-list start; paint stays in CSS.
    ADD_URI_SAFE_ATTR: ['viewbox', 'd', 'cx', 'cy', 'r', 'x', 'y', 'width', 'height', 'rx', 'type', 'start', 'role'],
    ADD_ATTR: ['target']
  })
}

// The text a reader sees, shared with the main process's notification previews.
export { plainTextOf } from '../../shared/plain-text'
