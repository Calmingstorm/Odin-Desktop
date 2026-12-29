<script setup lang="ts">
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { ask } from '../../dialog'
import { settingsUnavailableText as unavailableText } from '../../capability'
import { management } from '../../stores/management'
import { onSettingsMount } from '../../stores/settings'
import { deletePreset, loadPersonality, savePersonality, savePreset, stateStore } from '../../stores/state'
import { displayProfile, loadDisplayProfile, removeDisplayPicture } from '../../stores/display-profile'
import AvatarPicker from '../../components/AvatarPicker.vue'
import type { DisplayPictureTarget } from '../../../../shared/api'
import appIcon from '../../../../../resources/icon.svg'
import SettingsSection from '../../components/settings/SettingsSection.vue'
import SettingsRow from '../../components/settings/SettingsRow.vue'

onSettingsMount(loadPersonality)
onMounted(() => void loadDisplayProfile())

/** The choice as edited here. Each field follows what Odin has until the user changes it. */
const choice = reactive({ preset: '', custom_name: '', custom_identity: '', custom_voice: '' })
type ChoiceField = keyof typeof choice
const edited = { preset: 0, custom_name: 0, custom_identity: 0, custom_voice: 0 }
const accepted = { ...edited }
function edit(field: ChoiceField): void {
  edited[field] += 1
}
watch(
  () => stateStore.personality,
  (p) => {
    if (!p) return
    const incoming = { preset: p.preset, custom_name: p.custom_name, custom_identity: p.custom_identity, custom_voice: p.custom_voice }
    for (const field of Object.keys(incoming) as ChoiceField[]) {
      if (edited[field] === accepted[field]) choice[field] = incoming[field]
    }
  },
  { immediate: true }
)

const shown = computed(() => (choice.preset === 'custom' ? null : stateStore.personality?.presets[choice.preset]))

/** A saved preset by its own name, which tells apart presets that share a display name. */
function savedPresetLabel(key: string): string {
  const name = stateStore.personality?.presets[key]?.name
  return name && name !== key ? `${key} (${name}, yours)` : `${key} (yours)`
}
const draft = reactive({ name: '', display_name: '', identity: '', voice: '' })
const presetError = ref('')
const presetErrorField = ref<'name' | 'content' | null>(null)
watch(draft, () => {
  presetError.value = ''
  presetErrorField.value = null
})
watch(() => stateStore.unavailable.personality, (unavailable) => {
  if (unavailable) presetError.value = ''
})

async function save(): Promise<void> {
  // The core replaces all four fields, defaulting omitted custom fields to empty strings.
  // A preset switch keeps persisted custom text, not an unsaved hidden custom draft.
  const custom = stateStore.personality
  const change = choice.preset === 'custom' ? { ...choice } : {
    preset: choice.preset,
    custom_name: custom?.custom_name ?? '',
    custom_identity: custom?.custom_identity ?? '',
    custom_voice: custom?.custom_voice ?? ''
  }
  const sent = { ...edited }
  await savePersonality(change, () => {
    // Only successful submitted fields can follow the readback. An edit made during the write or readback,
    // even back to an older value, has a newer generation and stays available for the next Save.
    const fields: ChoiceField[] = change.preset === 'custom' ? ['preset', 'custom_name', 'custom_identity', 'custom_voice'] : ['preset']
    for (const field of fields) accepted[field] = sent[field]
  })
}

async function saveAsPreset(): Promise<void> {
  presetError.value = ''
  presetErrorField.value = null
  if (!draft.name.trim()) {
    presetError.value = 'Name the preset.'
    presetErrorField.value = 'name'
    return
  }
  if (!draft.identity.trim() && !draft.voice.trim()) {
    presetError.value = 'Give it an identity, a voice, or both.'
    presetErrorField.value = 'content'
    return
  }
  const sent = JSON.stringify(draft)
  const saved = await savePreset({ name: draft.name.trim(), display_name: draft.display_name.trim() || undefined, identity: draft.identity, voice: draft.voice })
  // Clear only what was saved: a preset typed meanwhile stays.
  if (saved && JSON.stringify(draft) === sent) Object.assign(draft, { name: '', display_name: '', identity: '', voice: '' })
}

async function remove(name: string): Promise<void> {
  const confirmed = await ask({ title: 'Delete this preset?', message: `${name} is removed. If it's in use, Odin goes back to his own.`, confirmLabel: 'Delete', danger: true })
  // Its chat picture goes with it.
  if (confirmed && await deletePreset(name)) await removeDisplayPicture({ target: 'personality', key: name })
}

/** The picture for the personality chosen above: per preset key, "custom" for the custom personality. */
const pictureFor = computed(() => {
  const key = choice.preset
  const name = key === 'custom' ? choice.custom_name : stateStore.personality?.presets[key]?.name
  return { key, name: (name ?? '').split(',')[0]!.trim() || 'Odin' }
})
const pictureTarget = computed<DisplayPictureTarget>(() => ({ target: 'personality', key: pictureFor.value.key }))

function cancel(): void {
  const saved = stateStore.personality
  if (!saved) return
  for (const field of Object.keys(choice) as ChoiceField[]) {
    edit(field)
    accepted[field] = edited[field]
    choice[field] = saved[field]
  }
}
function cancelPreset(): void {
  Object.assign(draft, { name: '', display_name: '', identity: '', voice: '' })
  presetError.value = ''
  presetErrorField.value = null
}
</script>

<template>
  <SettingsSection v-if="stateStore.unavailable.personality" title="Who Odin is" aria-label="Personality">
    <p class="manage-desc" role="status">{{ unavailableText('Personality') }}</p>
  </SettingsSection>
  <p v-else-if="!stateStore.personality && stateStore.errors.personality" class="warn">{{ stateStore.errors.personality }}</p>
  <p v-else-if="!stateStore.personality && !stateStore.unavailable.personality" role="status">Loading personality.</p>
  <SettingsSection v-if="stateStore.personality" title="Who Odin is" aria-label="Personality">
    <SettingsRow label="Preset" description="New requests use the saved identity and voice." control-id="personality-preset">
      <select id="personality-preset" v-model="choice.preset" @change="edit('preset')">
        <option v-for="key in stateStore.personality.builtin_presets" :key="key" :value="key">{{ stateStore.personality.presets[key]?.name ?? key }}</option>
        <option v-for="key in stateStore.personality.user_presets" :key="key" :value="key">{{ savedPresetLabel(key) }}</option>
        <option value="custom">Custom</option>
      </select>
    </SettingsRow>
    <SettingsRow v-if="pictureFor.key" label="Picture" :description="`Shown beside ${pictureFor.name}'s replies while this personality is in use.`">
      <AvatarPicker :target="pictureTarget" :picture="displayProfile.personalities.get(pictureFor.key) ?? null" :label="`${pictureFor.name}'s picture`" :fallback="appIcon" />
    </SettingsRow>
    <template v-if="shown">
      <SettingsRow label="Identity" full-width><p class="manage-desc">{{ shown.identity }}</p></SettingsRow>
      <SettingsRow label="Voice" full-width><p class="manage-desc">{{ shown.voice }}</p></SettingsRow>
    </template>
    <template v-else>
      <SettingsRow label="Name" control-id="personality-name"><input id="personality-name" v-model="choice.custom_name" @input="edit('custom_name')" maxlength="200" /></SettingsRow>
      <SettingsRow label="Identity" control-id="personality-identity" full-width><textarea id="personality-identity" v-model="choice.custom_identity" @input="edit('custom_identity')" rows="4" /></SettingsRow>
      <SettingsRow label="Voice" control-id="personality-voice" full-width><textarea id="personality-voice" v-model="choice.custom_voice" @input="edit('custom_voice')" rows="4" /></SettingsRow>
    </template>
    <div class="panel-actions">
      <button class="ghost" aria-label="Save personality" :disabled="management.busy.personality" @click="save">Save</button>
      <button class="ghost" aria-label="Cancel personality changes" @click="cancel">Cancel</button>
    </div>
    <p v-if="management.notes.personality" class="manage-note" role="status">{{ management.notes.personality }}</p>
    <p v-if="stateStore.errors.personality" class="warn">{{ stateStore.errors.personality }}</p>
  </SettingsSection>

  <SettingsSection v-if="stateStore.personality" title="Your presets" aria-label="Your presets">
    <ul class="manage-list">
      <li v-for="key in stateStore.personality.user_presets" :key="key" class="manage-row">
        <div class="manage-line">
          <code class="manage-name">{{ key }}</code>
          <span class="manage-count">{{ stateStore.personality.presets[key]?.name }}</span>
          <span class="manage-actions"><button class="ghost danger-item" :aria-label="`Delete preset ${key}…`" @click="remove(key)">Delete…</button></span>
        </div>
        <p v-if="management.notes[`preset:${key}`]" class="manage-note" role="status">{{ management.notes[`preset:${key}`] }}</p>
      </li>
    </ul>
    <p v-if="!stateStore.personality.user_presets.length" class="manage-desc">No saved presets. Create one below.</p>
  </SettingsSection>
  <SettingsSection v-if="stateStore.personality" title="Save a preset">
    <SettingsRow label="Name" control-id="preset-name" description="A short name for this preset."><input id="preset-name" v-model="draft.name" maxlength="64" placeholder="night_shift" :aria-invalid="presetErrorField === 'name' || undefined" :aria-describedby="presetErrorField === 'name' ? 'preset-validation-error' : undefined" /></SettingsRow>
    <SettingsRow label="Shown as" control-id="preset-display-name"><input id="preset-display-name" v-model="draft.display_name" maxlength="200" placeholder="Night shift" /></SettingsRow>
    <SettingsRow label="Identity" control-id="preset-identity" full-width><textarea id="preset-identity" v-model="draft.identity" rows="3" :aria-invalid="presetErrorField === 'content' || undefined" :aria-describedby="presetErrorField === 'content' ? 'preset-validation-error' : undefined" /></SettingsRow>
    <SettingsRow label="Voice" control-id="preset-voice" full-width><textarea id="preset-voice" v-model="draft.voice" rows="3" :aria-invalid="presetErrorField === 'content' || undefined" :aria-describedby="presetErrorField === 'content' ? 'preset-validation-error' : undefined" /></SettingsRow>
    <div class="panel-actions"><button class="ghost" :disabled="management.busy.preset" @click="saveAsPreset">Save preset</button><button class="ghost" aria-label="Cancel preset draft" @click="cancelPreset">Cancel</button></div>
    <p v-if="presetError" id="preset-validation-error" class="warn" role="alert">{{ presetError }}</p>
    <p v-else-if="management.notes.preset" class="manage-note" role="status">{{ management.notes.preset }}</p>
  </SettingsSection>
</template>
