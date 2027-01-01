// The code block toolbar on the HTML the app's own Markdown renderer writes: copy, line numbers, wrap and the large view.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { onCodeCopyClick } from '../../src/renderer/src/code-copy'
import { renderHtml } from '../../src/renderer/src/markdown'
import Message from '../../src/renderer/src/components/Message.vue'
import { mount } from './component-host'
import { parse, smallDocument, type Tag } from './small-dom'

vi.mock('dompurify', () => ({ default: { sanitize: (html: string) => html } }))

const copyText = vi.fn(async (_text: string) => ({ ok: true }))
const click = (target: Tag): void => onCodeCopyClick({ target: target as unknown as EventTarget })
const button = (root: Tag, name: string): Tag => root.querySelector(`.${name}`)!
const numbers = (root: Tag): Array<string | undefined> => root.querySelectorAll('.line-no').map((mark) => mark.dataset.number)

beforeEach(() => {
  vi.useFakeTimers()
  vi.stubGlobal('window', { odin: { copyText } })
  vi.stubGlobal('document', smallDocument)
  vi.stubGlobal('NodeFilter', { SHOW_TEXT: 4 })
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); copyText.mockClear() })

describe('code blocks', () => {
  const source = 'def report():\n    """Two lines\n    in one string."""\n\n    return "a\\tb"\n'
  const message = () => parse(renderHtml(`Before\n\n\`\`\`python\n${source}\`\`\`\n\nAfter`))

  it('numbers every line, also inside a highlighted string, and never copies a number', async () => {
    const root = message(), code = root.querySelector('code')!
    expect(code.querySelectorAll('.hljs-string').length).toBeGreaterThan(0)
    click(button(root, 'code-lines'))
    expect(numbers(root)).toEqual(['1', '2', '3', '4', '5'])
    expect(code.textContent).toBe(source)
    expect(root.querySelectorAll('.line-no').every((mark) => mark.getAttribute('aria-hidden') === 'true')).toBe(true)
    expect(button(root, 'code-lines').getAttribute('aria-pressed')).toBe('true')
    click(button(root, 'code-lines'))
    click(button(root, 'code-lines'))
    expect(numbers(root)).toHaveLength(5)
    click(button(root, 'code-copy'))
    await vi.advanceTimersByTimeAsync(0)
    expect(copyText).toHaveBeenCalledExactlyOnceWith(source)
    expect(button(root, 'copy-status').textContent).toBe('Copied')
    await vi.advanceTimersByTimeAsync(1500)
    expect(button(root, 'copy-status').textContent).toBe('')
  })

  it('numbers code without a closing line break, and a single line', () => {
    for (const [text, count] of [['one', 1], ['one\ntwo', 2], ['\n\n', 2]] as const) {
      const root = parse(`<div class="code-block"><div class="code-bar"><button class="code-lines" aria-pressed="false">1</button></div><pre><code>${text}</code></pre></div>`)
      click(button(root, 'code-lines'))
      expect(numbers(root)).toHaveLength(count)
      expect(root.querySelector('code')!.textContent).toBe(text)
    }
  })

  it('opens a large view and brings the chosen wrap and numbers back to the message', () => {
    const root = message()
    button(root, 'copy-status').textContent = 'Copied'
    click(button(root, 'code-expand'))
    const dialog = root.querySelector('dialog')!
    expect(dialog.open).toBe(true)
    expect(dialog.getAttribute('aria-label')).toBe('Expanded code')
    expect(button(dialog, 'copy-status').textContent).toBe('')
    expect(button(dialog, 'code-close').getAttribute('autofocus')).toBe('')
    expect(dialog.querySelector('code')!.textContent).toBe(source)
    expect(dialog.dispatch('keydown')).toBe(false) // the chat's own shortcuts stay quiet
    click(button(dialog, 'code-lines'))
    click(button(dialog, 'code-wrap'))
    expect(numbers(root.querySelector('.code-block')!)).toEqual([])
    dialog.dispatch('click', dialog.querySelector('pre')!)
    expect(dialog.open).toBe(true)
    dialog.dispatch('click') // beside the code
    expect(root.querySelector('dialog')).toBeNull()
    expect(numbers(root)).toHaveLength(5)
    expect(button(root, 'code-lines').getAttribute('aria-pressed')).toBe('true')
    expect(button(root, 'code-wrap').getAttribute('aria-pressed')).toBe('false')
  })

  it('closes the large view by its button and changes nothing that was not changed there', () => {
    const root = message()
    click(button(root, 'code-expand'))
    click(button(root.querySelector('dialog')!, 'code-close'))
    expect(root.querySelector('dialog')).toBeNull()
    expect(numbers(root)).toEqual([])
    expect(button(root, 'code-wrap').getAttribute('aria-pressed')).toBe('true')
  })

  it('copies a table for a spreadsheet and says so when the clipboard is not available', async () => {
    const root = parse(renderHtml('| Disk | Free |\n|---|---|\n| / | 20 GB |\n| /data | 1 TB |'))
    const copy = root.querySelector('.copy-table')!
    click(copy.querySelector('span')!)
    await vi.advanceTimersByTimeAsync(0)
    expect(copyText).toHaveBeenCalledExactlyOnceWith('Disk\tFree\n/\t20 GB\n/data\t1 TB')
    expect(copy.textContent).toContain('Copied')
    copyText.mockRejectedValueOnce(new Error('closed'))
    click(copy)
    await vi.advanceTimersByTimeAsync(0)
    expect(copy.textContent).toContain("Couldn't copy")
    await vi.advanceTimersByTimeAsync(1500)
    expect(copy.textContent).toContain('Copy table')
    click(root.querySelector('table')!)
    expect(copyText).toHaveBeenCalledTimes(2)
  })
  it('copies code from a progress note too', async () => {
    const note = { id: 'n', role: 'update' as const, text: 'Update: Running\n\n```sh\nuptime\n```', created_at: '2027-01-01T12:00:00Z' }
    const view = mount(Message, { message: note, conversationId: 'chat' })
    try {
      const body = view.root.findAll((node) => node.props.class === 'update-body md')[0]!
      expect(String(body.props.innerHTML)).not.toContain('Update:')
      body.fire('click', { target: button(parse(String(body.props.innerHTML)), 'code-copy') })
      await vi.advanceTimersByTimeAsync(0)
      expect(copyText).toHaveBeenCalledExactlyOnceWith('uptime\n')
    } finally { view.unmount() }
  })
})
