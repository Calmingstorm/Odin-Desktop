// A small document for the app's own rendered Markdown: what the delegated code block handler reads and changes.
import { matches, type Element } from './page'

type Child = Tag | TextPiece
type Listener = (event: { target: Tag; stopPropagation: () => void }) => void
const VOID = new Set(['br', 'hr', 'img', 'input', 'path', 'circle', 'rect', 'line'])
const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'", '#x27': "'", nbsp: '\u00a0' }
const decode = (text: string): string => text.replace(/&(amp|lt|gt|quot|#39|#x27|nbsp);/g, (_, name: string) => ENTITIES[name]!)

export class TextPiece {
  parent: Tag | null = null
  constructor(readonly data: string) {}
  get length(): number { return this.data.length }
  get textContent(): string { return this.data }
  cloneNode(): TextPiece { return new TextPiece(this.data) }
  replaceWith(piece: Tag): void {
    const at = this.parent!
    at.put(at.nodes.indexOf(this), [piece], 1)
    this.parent = null
  }
}

export class Tag implements Element<Tag> {
  parent: Tag | null = null
  nodes: Child[] = []
  open = false
  private readonly attributes = new Map<string, string>()
  private readonly listeners: Array<{ type: string; run: Listener; once: boolean }> = []
  readonly dataset = new Proxy({} as Record<string, string>, {
    get: (_, key) => this.attributes.get(`data-${String(key)}`),
    set: (_, key, value) => (this.attributes.set(`data-${String(key)}`, String(value)), true)
  })
  constructor(readonly tag: string) {}

  attribute(name: string): string | null { return this.attributes.get(name) ?? null }
  getAttribute(name: string): string | null { return this.attribute(name) }
  setAttribute(name: string, value: string): void { this.attributes.set(name, value) }
  get className(): string { return this.attribute('class') ?? '' }
  set className(value: string) { this.setAttribute('class', value) }
  get classList(): { contains: (name: string) => boolean } { return { contains: (name) => this.className.split(/\s+/).includes(name) } }

  get textContent(): string { return this.nodes.map((node) => node.textContent).join('') }
  set textContent(text: string) { this.nodes = []; this.append(text) }
  get rows(): Tag[] { return this.querySelectorAll('tr') }
  get cells(): Tag[] { return this.querySelectorAll('th, td') }

  put(at: number, added: Array<Child | string>, removed = 0): void {
    // A fragment gives up its children, like the real one.
    const flat = added.flatMap((node) => typeof node === 'string' ? [new TextPiece(node)] : node instanceof Tag && node.tag === '#fragment' ? node.nodes.splice(0) : [node])
    for (const node of flat) node.parent = this
    this.nodes.splice(at, removed, ...flat)
  }
  append(...nodes: Array<Child | string>): void { this.put(this.nodes.length, nodes.filter((node) => node !== '')) }
  prepend(...nodes: Child[]): void { this.put(0, nodes) }
  after(node: Tag): void { this.parent!.put(this.parent!.nodes.indexOf(this) + 1, [node]) }
  remove(): void {
    this.parent?.nodes.splice(this.parent.nodes.indexOf(this), 1)
    this.parent = null
  }
  cloneNode(): Tag {
    const copy = new Tag(this.tag)
    for (const [name, value] of this.attributes) copy.setAttribute(name, value)
    copy.append(...this.nodes.map((node) => node.cloneNode()))
    return copy
  }

  closest(selector: string): Tag | null {
    for (let node: Tag | null = this; node; node = node.parent) if (matches(node, selector)) return node
    return null
  }
  all(): Child[] { return this.nodes.flatMap((node) => node instanceof Tag ? [node, ...node.all()] : [node]) }
  querySelectorAll(selector: string): Tag[] { return this.all().filter((node): node is Tag => node instanceof Tag && matches(node, selector)) }
  querySelector(selector: string): Tag | null { return this.querySelectorAll(selector)[0] ?? null }

  addEventListener(type: string, run: Listener, options?: { once?: boolean }): void { this.listeners.push({ type, run, once: Boolean(options?.once) }) }
  /** Runs this element's own listeners. Returns false when one of them kept the event from going further. */
  dispatch(type: string, target: Tag = this): boolean {
    let passed = true
    for (const listener of this.listeners.filter((one) => one.type === type)) {
      if (listener.once) this.listeners.splice(this.listeners.indexOf(listener), 1)
      listener.run({ target, stopPropagation: () => { passed = false } })
    }
    return passed
  }
  showModal(): void { if (this.open) throw new Error('the dialog is open already'); this.open = true }
  close(): void { if (this.open) { this.open = false; this.dispatch('close') } }
}

export function parse(html: string): Tag {
  const root = new Tag('div')
  let at = root
  for (const [text, closing, name, attributes, empty] of html.matchAll(/<(\/?)([a-zA-Z][\w-]*)((?:\s+[^\s=>/]+(?:="[^"]*")?)*)\s*(\/?)>|[^<]+/g)) {
    if (!name) { at.append(decode(text)); continue }
    if (closing) {
      if (at.tag !== name) throw new Error(`</${name}> closes <${at.tag}>`)
      at = at.parent!
      continue
    }
    const tag = new Tag(name)
    for (const [, key, value] of attributes!.matchAll(/([^\s=]+)(?:="([^"]*)")?/g)) tag.setAttribute(key!, decode(value ?? ''))
    at.append(tag)
    if (!empty && !VOID.has(name)) at = tag
  }
  if (at !== root) throw new Error(`<${at.tag}> is never closed`)
  return root
}

export const smallDocument = {
  createElement: (tag: string) => new Tag(tag),
  createDocumentFragment: () => new Tag('#fragment'),
  createTreeWalker(root: Tag) {
    const texts = root.all().filter((node) => node instanceof TextPiece)
    let index = -1
    return { nextNode: () => ++index < texts.length, get currentNode() { return texts[index] } }
  }
}
