// In-window shortcuts use the platform's command key: ⌘ on a Mac, Ctrl elsewhere. A Mac also accepts Ctrl, so a
// shortcut someone learned on another system still works there. Electron reports every Mac as "MacIntel".
export const onMac = /^Mac/i.test(globalThis.navigator?.platform ?? '')

/** Whether the event carries the platform's command key. */
export function commandKey(event: Pick<KeyboardEvent, 'ctrlKey' | 'metaKey'>, mac = onMac): boolean {
  return event.ctrlKey || (mac && event.metaKey)
}

/**
 * Whether the event opens the chat search: Ctrl+K or Ctrl+Shift+F, on a Mac ⌘K or ⇧⌘F. Ctrl+K alone stays with the Mac,
 * where it deletes to the end of the line in every text field.
 */
export function searchKey(event: Pick<KeyboardEvent, 'ctrlKey' | 'metaKey' | 'shiftKey' | 'key'>, mac = onMac): boolean {
  const key = event.key.toLowerCase()
  return (key === 'f' && event.shiftKey && commandKey(event, mac)) || (key === 'k' && (mac ? event.metaKey : event.ctrlKey))
}

/** A shortcut as the platform writes it: "⌘," or "⇧⌘F" on a Mac, "Ctrl+," or "Ctrl+Shift+F" elsewhere. */
export function shortcutLabel(key: string, { shift = false }: { shift?: boolean } = {}, mac = onMac): string {
  return mac ? `${shift ? '⇧' : ''}⌘${key}` : `Ctrl+${shift ? 'Shift+' : ''}${key}`
}
