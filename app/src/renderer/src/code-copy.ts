import { odin } from './bridge'

/** Use the already sanitized DOM. Never include toolbar text or line numbers in the clipboard. */
export function tableText(table: HTMLTableElement): string {
  return Array.from(table.rows, row => Array.from(row.cells, cell =>
    (cell.textContent ?? '').replace(/[\t\r\n]+/g, ' ')).join('\t')).join('\n')
}

const resets = new WeakMap<HTMLElement, ReturnType<typeof setTimeout>>()
async function copy(text: string, label: HTMLElement): Promise<void> {
  let ok = false
  try { ok = (await odin.copyText(text)).ok } catch { /* bridge unavailable */ }
  clearTimeout(resets.get(label))
  label.textContent = ok ? 'Copied' : "Couldn't copy"
  resets.set(label, setTimeout(() => {
    label.textContent = label.closest('.copy-table') ? 'Copy table' : ''
    resets.delete(label)
  }, 1500))
}

// Number logical lines lazily. Leave every newline, blank, indentation and multiline
// highlight span intact so selection and copying work with either wrap setting.
function numberLines(code: HTMLElement): void {
  if (code.querySelector('.line-no')) return
  const walker = document.createTreeWalker(code, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  while (walker.nextNode()) nodes.push(walker.currentNode as Text)
  let number = 1
  function marker(): HTMLElement {
    const span = document.createElement('span')
    span.className = 'line-no'
    span.setAttribute('aria-hidden', 'true')
    span.dataset.number = String(number++)
    return span
  }
  code.prepend(marker())
  for (const [i, node] of nodes.entries()) {
    if (!node.data.includes('\n')) continue
    const fragment = document.createDocumentFragment()
    let start = 0
    for (let end = node.data.indexOf('\n'); end !== -1; end = node.data.indexOf('\n', start)) {
      fragment.append(node.data.slice(start, end + 1))
      start = end + 1
      if (start < node.length || i < nodes.length - 1) fragment.append(marker())
    }
    if (start < node.length) fragment.append(node.data.slice(start))
    node.replaceWith(fragment)
  }
}

function expand(block: HTMLElement): void {
  const dialog = document.createElement('dialog')
  dialog.className = 'code-viewer md'
  dialog.setAttribute('aria-label', 'Expanded code')
  const large = block.cloneNode(true) as HTMLElement
  large.querySelector('.copy-status')!.textContent = ''
  large.querySelector('.code-close')!.setAttribute('autofocus', '')
  dialog.append(large)
  // Keep the dialog inside the same delegated Markdown surface. A rerender or navigation
  // removes it together with its source. Native modality handles focus trapping and Escape.
  block.after(dialog)
  dialog.addEventListener('keydown', e => e.stopPropagation())
  dialog.addEventListener('click', e => { if (e.target === dialog) dialog.close() })
  dialog.addEventListener('close', () => {
    for (const action of ['lines', 'wrap']) {
      const state = large.querySelector(`.code-${action}`)?.getAttribute('aria-pressed')
      const original = block.querySelector(`.code-${action}`)
      if (state && original && state !== original.getAttribute('aria-pressed')) {
        if (action === 'lines' && state === 'true') numberLines(block.querySelector('code')!)
        original.setAttribute('aria-pressed', state)
      }
    }
    dialog.remove()
  }, { once: true })
  dialog.showModal()
}

/** One delegated handler for messages, updates, reports and agent results. */
export function onCodeCopyClick(event: Pick<MouseEvent, 'target'>): void {
  const button = (event.target as Element | null)?.closest?.<HTMLButtonElement>('.code-bar button, .copy-table')
  if (!button) return
  if (button.classList.contains('copy-table')) {
    const table = button.closest('.table-wrap')?.querySelector('table')
    if (table) void copy(tableText(table), button.querySelector('span')!)
    return
  }
  const block = button.closest<HTMLElement>('.code-block')
  const code = block?.querySelector('code')
  if (!block || !code) return
  switch (button.className) {
    case 'code-copy': void copy(code.textContent ?? '', block.querySelector('.copy-status')!); break
    case 'code-close': button.closest('dialog')?.close(); break
    case 'code-expand': expand(block); break
    case 'code-lines':
    case 'code-wrap': {
      const enabled = button.getAttribute('aria-pressed') !== 'true'
      if (enabled && button.className === 'code-lines') numberLines(code)
      button.setAttribute('aria-pressed', String(enabled))
    }
  }
}
