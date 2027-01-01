import type { ViewPreferences } from '../shared/api'
import { setViewPreferenceSchema } from './schemas'
import { objectRecord } from './window-state'

/** Project only the window's own strings. One bad entry must not hide the other preferences. */
export function loadViewPreferences(raw: unknown): ViewPreferences {
  const saved = objectRecord(raw)
  const preferences: ViewPreferences = {}
  const { key, value } = setViewPreferenceSchema.shape
  for (const name of key.options) {
    const parsed = value.safeParse(saved[name])
    if (parsed.success) preferences[name] = parsed.data
  }
  return preferences
}
