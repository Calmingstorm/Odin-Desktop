<script setup lang="ts">
// Settings → General owns the only live-updates switch. One setting for every conversation.
import { computed, ref } from 'vue'
import { useLiveUpdatesField } from '../live-updates'
import { editableHere } from '../settings-form'
import { saveField, settings } from '../stores/settings'
import SettingsSwitch from './settings/SettingsSwitch.vue'
import SettingsRow from './settings/SettingsRow.vue'
import { settingsControlId } from '../settings-accessibility'
import { GENERAL_LIVE_UPDATES } from '../settings-presentation'

const field = useLiveUpdatesField()
const id = settingsControlId('curated', 'live_updates')
const status = computed(() => settings.fields.live_updates)
const saving = ref(false)
/** Remounts the switch after a refused save, so it shows the saved value again. */
const generation = ref(0)
const checked = computed(() => field.value?.desired === true)
const failed = computed(() => status.value?.status === 'error')
/** What a screen reader hears. After a save whose outcome is unknown, "not changed" would be a guess. */
const announced = computed(() => !failed.value ? ''
  : `${status.value?.unknown ? 'Live updates: the change may not have been saved.' : 'Live updates not changed:'} ${status.value?.message ?? ''}`)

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
  <SettingsRow v-if="field" :label="GENERAL_LIVE_UPDATES.label" :control-id="id"
    description="Let Odin post short progress notes while working. These don’t send notifications or count as unread.">
    <SettingsSwitch
      :id="id"
      :described-by="`${id}-description`"
      :key="generation"
      label="Live updates"
      :checked="checked"
      :disabled="saving || status?.status === 'saving' || !editableHere(field)"
      :invalid="failed"
      @change="change"
    />
    <template #note><p v-if="failed" class="warn" role="status">{{ announced }}</p></template>
  </SettingsRow>
</template>
