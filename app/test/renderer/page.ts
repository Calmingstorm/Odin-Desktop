// What a component asks of the page around it: lookups, focus and connection, answered from the tree it really
// rendered. A selector this doesn't know throws, so a test can't pass on a lookup nobody made.
import { vi } from 'vitest'
import { Host, type Mounted } from './component-host'

export interface Element<T> {
  readonly tag: string
  parent: T | null
  attribute(name: string): string | null
}

function compound<T extends Element<T>>(node: T, selector: string): boolean {
  const tag = /^[a-z][\w-]*/i.exec(selector)?.[0]
  if (tag && tag.toLowerCase() !== node.tag.toLowerCase()) return false
  for (let rest = selector.slice(tag?.length ?? 0); rest;) {
    const part = /^(?:#([\w.:-]+)|\.([\w-]+)|\[([\w-]+)(?:=["']?([^\]"']*)["']?)?\]|:not\(([^()]+)\)|:(disabled))/.exec(rest)
    if (!part) throw new Error(`selector not understood: ${selector}`)
    const [text, id, name, key, value, not, disabled] = part
    const found = id ? node.attribute('id') === id
      : name ? (node.attribute('class') ?? '').split(/\s+/).includes(name)
      : key ? (value === undefined ? node.attribute(key) !== null : node.attribute(key) === value)
      : not ? !compound(node, not) : Boolean(disabled) && node.attribute('disabled') !== null
    if (!found) return false
    rest = rest.slice(text.length)
  }
  return true
}

/** Tags, ids, classes, attributes, :disabled and :not(), descendants and lists of them. */
export function matches<T extends Element<T>>(node: T, selector: string): boolean {
  return selector.split(',').some((one) => {
    const parts = one.trim().split(/\s+(?![^[]*\])/)
    if (!compound(node, parts.pop()!)) return false
    for (let at = node.parent; parts.length && at; at = at.parent) if (compound(at, parts.at(-1)!)) parts.pop()
    return !parts.length
  })
}

declare module './component-host' {
  interface Host extends Element<Host> {
    focus(): void
    click(): unknown
    contains(node: Host | null): boolean
    querySelector(selector: string): Host | null
    querySelectorAll(selector: string): Host[]
  }
}

/** Puts a page around the rendered components. `show` adds a mounted one to it, as the app's window does. */
export function openPage(extra: Record<string, unknown> = {}) {
  const body = new Host('body')
  let focused: Host | null = null
  const listeners: Record<string, Array<(event: unknown) => void>> = {}
  const page = {
    body, hidden: false, visibilityState: 'visible', hasFocus: () => true,
    get activeElement(): Host { return focused && body.contains(focused) ? focused : body },
    getElementById: (id: string) => body.findAll((node) => node.props.id === id)[0] ?? null,
    querySelector: (selector: string) => body.querySelector(selector),
    addEventListener: (type: string, fn: (event: unknown) => void) => { (listeners[type] ??= []).push(fn) },
    removeEventListener: (type: string, fn: (event: unknown) => void) => { listeners[type] = (listeners[type] ?? []).filter((one) => one !== fn) },
    ...extra
  }
  const own: Record<string, PropertyDescriptor> = {
    __v_skip: { value: true },
    attribute: { value(this: Host, name: string) {
      const value = this.props[name]
      if (value === undefined || value === null || (value === false && !name.startsWith('aria-'))) return null
      return value === true && !name.startsWith('aria-') ? '' : String(value)
    } },
    getAttribute: { value(this: Host, name: string) { return this.attribute(name) } },
    hasAttribute: { value(this: Host, name: string) { return this.attribute(name) !== null } },
    tagName: { get(this: Host) { return this.tag.toUpperCase() } },
    parentElement: { get(this: Host) { return this.parent } },
    isConnected: { get(this: Host) { return body.contains(this) } },
    matches: { value(this: Host, selector: string) { return matches(this, selector) } },
    closest: { value(this: Host, selector: string): Host | null {
      for (let node: Host | null = this; node; node = node.parent) if (matches(node, selector)) return node
      return null
    } },
    contains: { value(this: Host, node: Host | null) {
      for (let at = node; at; at = at.parent) if (at === this) return true
      return false
    } },
    querySelectorAll: { value(this: Host, selector: string) { return this.findAll((node) => node.tag[0] !== '#' && matches(node, selector)) } },
    querySelector: { value(this: Host, selector: string) { return this.querySelectorAll(selector)[0] ?? null } },
    focus: { value(this: Host) { if (!this.props.disabled) focused = this } },
    click: { value(this: Host) { return this.props.disabled ? undefined : this.fire('click', { currentTarget: this }) } }
  }
  for (const [name, descriptor] of Object.entries(own)) Object.defineProperty(Host.prototype, name, { configurable: true, ...(descriptor.get ? {} : { writable: true }), ...descriptor })
  vi.stubGlobal('document', page)
  return {
    page, body,
    show(view: Mounted): Mounted {
      view.root.parent = body
      body.children.push(view.root)
      return view
    },
    dispatch(type: string, event: unknown): void { for (const fn of listeners[type] ?? []) fn(event) },
    close(): void { for (const name of Object.keys(own)) Reflect.deleteProperty(Host.prototype, name) }
  }
}

/** A key press as a listener receives it, remembering what the listener did with it. */
export function press(key: string, target: unknown, extra: Record<string, unknown> = {}) {
  return { key, target, currentTarget: target, preventDefault: vi.fn(), stopPropagation: vi.fn(), ...extra }
}
