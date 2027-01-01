// The text a reader sees, without Markdown syntax: for "Copy as plain text" in the renderer and for notification
// previews in the main process, which parse exactly as the chat view does. Lists keep their markers.
import MarkdownIt, { type Token } from 'markdown-it'

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })

export const plainTextOf = (text: string): string => plainTextOfTokens(md.parse(text, {}))

function plainTextOfTokens(tokens: Token[]): string {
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
  for (const token of tokens) {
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

/** A text that was cut can end inside a bold or code passage. The parser then leaves the opening mark in the text of the
 * last block: take out that one. Code stays as it is, and so do stars that belong to the text, as in 2 ** 3 or in a path. */
function dropOpenMarks(tokens: Token[]): Token[] {
  const pieces = (tokens.filter((token) => token.type === 'inline').at(-1)?.children ?? []).filter((child) => child.type === 'text').reverse()
  for (const open of [/^(.*)`(?=\S)/s, /^(.*)\*\*(?=[\p{L}\p{N}"'(])/su]) {
    const piece = pieces.find((child) => open.test(child.content))
    if (piece) piece.content = piece.content.replace(open, '$1')
  }
  return tokens
}

/** One line of a text for a list: what a reader sees, without line breaks or marks that were cut in half. */
export function previewLine(text: string, limit = 180): string {
  const part = text.slice(0, 4 * limit)
  const tokens = md.parse(part, {})
  const cut = part.length < text.length || /… \[shortened\]$/.test(part)
  const line = plainTextOfTokens(cut ? dropOpenMarks(tokens) : tokens).replace(/\s+/g, ' ').trim()
  return line.length > limit ? `${line.slice(0, limit).trimEnd()}…` : line.replace(/… \[shortened\]$/, '…')
}
