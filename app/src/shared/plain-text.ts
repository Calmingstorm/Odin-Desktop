// The text a reader sees, without Markdown syntax: for "Copy as plain text" in the renderer and for notification
// previews in the main process, which parse exactly as the chat view does. Lists keep their markers.
import MarkdownIt from 'markdown-it'

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })

export function plainTextOf(text: string): string {
  const blocks: string[] = []
  let current = ''
  let rows: string[] | null = null // a table's rows, one per line
  const lists: Array<{ ordered: boolean; next: number }> = []
  let listLines: string[] = []
  let marker = ''
  // A finished piece of text: a line of the enclosing list, or a block of its own.
  const emit = (piece: string): void => {
    if (!lists.length) {
      blocks.push(piece)
      return
    }
    const indent = '  '.repeat(lists.length - 1)
    piece.split('\n').forEach((line, i) => listLines.push(indent + (i === 0 && marker ? marker : '  ') + line))
    marker = ''
  }
  for (const token of md.parse(text, {})) {
    switch (token.type) {
      case 'inline':
        for (const child of token.children ?? []) {
          if (child.type === 'text' || child.type === 'code_inline' || child.type === 'image') current += child.content
          else if (child.type === 'softbreak' || child.type === 'hardbreak') current += '\n'
        }
        break
      case 'fence':
      case 'code_block':
        emit(token.content.replace(/\n$/, ''))
        break
      case 'paragraph_close':
      case 'heading_close':
        if (rows) break // a cell's paragraph
        emit(current)
        current = ''
        break
      case 'bullet_list_open':
      case 'ordered_list_open':
        lists.push({ ordered: token.type === 'ordered_list_open', next: Number(token.attrGet('start') ?? 1) })
        break
      case 'list_item_open': {
        const list = lists[lists.length - 1]
        marker = list?.ordered ? `${list.next++}. ` : '- '
        break
      }
      case 'bullet_list_close':
      case 'ordered_list_close':
        lists.pop()
        if (!lists.length) {
          blocks.push(listLines.join('\n'))
          listLines = []
        }
        break
      case 'table_open':
        rows = []
        break
      case 'th_close':
      case 'td_close':
        current += '\t'
        break
      case 'tr_close':
        rows?.push(current.replace(/\t$/, ''))
        current = ''
        break
      case 'table_close':
        if (rows) emit(rows.join('\n'))
        rows = null
        break
    }
  }
  if (current) blocks.push(current)
  return blocks.filter((b) => b !== '').join('\n\n').trim()
}

/** A text that was cut can end inside a code, link or bold passage. Close it, so that the parser reads the part like the whole.
 * Every other star stays, for it can belong to the text: *args, dist/*, 2 ** 3. */
function closeMarks(part: string): string {
  /** What the parser left as plain text in the last block. One sign stands for each piece of code and each mark it understood. */
  const rest = (text: string): string => {
    // In a table row that was cut, the parser adds the missing cells: those are empty.
    const last = md.parse(text, {}).filter((token) => ['inline', 'fence', 'code_block'].includes(token.type) && token.content).at(-1)
    return (last?.children ?? []).map((child) => (child.type === 'text' ? child.content : child.type.endsWith('break') ? '\n' : '\uFFFC')).join('')
  }
  let text = part
  if (/`$/.test(rest(text))) text = text.replace(/`+\s*$/, '') // a mark with nothing behind it yet
  if (/`/.test(rest(text))) text += '`'
  else if (/\]\(\S*$/.test(rest(text))) text = `${text.trimEnd()})`
  else if (/(?<![^\s"'([])\*+$/.test(text)) text = text.replace(/\*+$/, '')
  const plain = rest(text)
  // The cut can fall between the two stars that end a bold passage: then one is there already.
  if (/(?<!\S)["'([]*\*\*(?![\s*/.]|$)/.test(plain)) text = text.trimEnd() + (plain.endsWith('*') ? '*' : '**')
  else if (/(?<!\S)["'([]*\*\uFFFC/.test(plain) && text.endsWith('*')) text += '*'
  return text
}

/** One line of a text for a list: what a reader sees, without line breaks or marks that were cut in half. */
export function previewLine(text: string, limit = 180): string {
  const part = text.slice(0, 4 * limit).replace(/… \[shortened\]$/, '')
  const cut = part.length < text.length
  const line = plainTextOf(cut ? closeMarks(part) : part).replace(/\s+/g, ' ').trim()
  return cut || line.length > limit ? `${line.slice(0, limit).trimEnd()}…` : line
}
