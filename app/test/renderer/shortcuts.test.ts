import { describe, expect, it } from 'vitest'
import { commandKey, onMac, searchKey, shortcutLabel } from '../../src/renderer/src/shortcuts'

describe('in-window shortcuts follow the platform', () => {
  it('uses Ctrl off a Mac, exactly as before', () => {
    expect(commandKey({ ctrlKey: true, metaKey: false }, false)).toBe(true)
    expect(commandKey({ ctrlKey: false, metaKey: true }, false)).toBe(false)
    expect(shortcutLabel(',', {}, false)).toBe('Ctrl+,')
    expect(shortcutLabel('F', { shift: true }, false)).toBe('Ctrl+Shift+F')
    expect(shortcutLabel('.', {}, false)).toBe('Ctrl+.')
  })

  it('uses ⌘ on a Mac and still accepts Ctrl there', () => {
    expect(commandKey({ ctrlKey: false, metaKey: true }, true)).toBe(true)
    expect(commandKey({ ctrlKey: true, metaKey: false }, true)).toBe(true)
    expect(commandKey({ ctrlKey: false, metaKey: false }, true)).toBe(false)
    expect(shortcutLabel(',', {}, true)).toBe('⌘,')
    expect(shortcutLabel('F', { shift: true }, true)).toBe('⇧⌘F')
    expect(shortcutLabel('.', {}, true)).toBe('⌘.')
  })

  it('opens the search without taking Ctrl+K from text fields on a Mac', () => {
    const press = (key: string, held: Partial<Record<'ctrlKey' | 'metaKey' | 'shiftKey', boolean>>) =>
      ({ key, ctrlKey: false, metaKey: false, shiftKey: false, ...held })
    expect(searchKey(press('k', { ctrlKey: true }), false)).toBe(true)
    expect(searchKey(press('F', { ctrlKey: true, shiftKey: true }), false)).toBe(true)
    expect(searchKey(press('k', { metaKey: true }), true)).toBe(true)
    expect(searchKey(press('F', { metaKey: true, shiftKey: true }), true)).toBe(true)
    expect(searchKey(press('k', { ctrlKey: true }), true)).toBe(false)
    expect(searchKey(press('f', { ctrlKey: true }), false)).toBe(false)
    expect(searchKey(press('k', {}), true)).toBe(false)
  })

  it('reads the platform Electron reports', () => {
    expect(onMac).toBe(/^Mac/i.test(globalThis.navigator?.platform ?? ''))
  })
})
