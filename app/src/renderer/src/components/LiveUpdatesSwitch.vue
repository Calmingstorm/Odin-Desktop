<script setup lang="ts">
// The chat header's live-updates switch (Odin 4.35.0 carry): one setting for every
// conversation, the same `live_updates` field Settings → General shows.
import { computed, onMounted, ref, watch } from 'vue'
import { odin } from '../bridge'
import { state } from '../store'
import { editableHere } from '../settings-form'
import { loadSettings, saveField, settings } from '../stores/settings'
import SettingsSwitch from './settings/SettingsSwitch.vue'

const field = computed(() => settings.meta?.fields.find((item) => item.path === 'live_updates') ?? null)
const status = computed(() => settings.fields.live_updates)
const saving = ref(false)
/** Remounts the switch after a refused save, so it shows the saved value again. */
const generation = ref(0)
const checked = computed(() => field.value?.desired === true)
const failed = computed(() => status.value?.status === 'error')
const title = computed(() =>
  failed.value
    ? `Live updates: ${status.value?.message ?? 'the change was not saved'}`
    : 'Live updates: post short progress notes in the conversation while Odin works'
)

/** Reads the settings once the core is connected, if nothing else has (Settings does when it opens). */
function ensureLoaded(): void {
  if (state.app.link !== 'ready' || settings.meta || settings.unavailable) return
  // A preload without the settings method has no switch to show; never an unhandled rejection.
  if (typeof (odin as unknown as Record<string, unknown>).settingsSchema !== 'function') return
  void loadSettings().catch(() => undefined)
}
onMounted(ensureLoaded)
watch(() => state.app.link, ensureLoaded)

async function change(value: boolean): Promise<void> {
  const current = field.value
  if (!current || saving.value || !editableHere(current)) {
    generation.value += 1
    return
  }
  saving.value = true
  try {
    if (!(await saveField(current, value))) generation.value += 1
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <label v-if="field" class="status-item live-updates" :class="{ failed }" :title="title">
    <SettingsSwitch
      id="live-updates-switch"
      :key="generation"
      label="Live updates"
      :checked="checked"
      :disabled="saving || status?.status === 'saving' || !editableHere(field)"
      :invalid="failed"
      @change="change"
    />
    <span aria-hidden="true">Live updates</span>
    <span class="sr-only" role="status">{{ failed ? `Live updates not changed: ${status?.message ?? ''}` : '' }}</span>
  </label>
</template>
