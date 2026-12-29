<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { ConfigField } from '../../../../shared/api'
import { odin } from '../../bridge'
import { ask } from '../../dialog'
import { settingsControlId } from '../../settings-accessibility'
import { editableHere, isSecret, SecretDrafts } from '../../settings-form'
import { clearSecret, setSecret, settings } from '../../stores/settings'
import { state as appState } from '../../store'
import SettingsRow from './SettingsRow.vue'

const props = defineProps<{ field: ConfigField; label: string; help?: string }>()
const field = computed(() => settings.meta?.fields.find((item) => item.path === props.field.path) ?? props.field)
const id = computed(() => settingsControlId('curated', field.value.path))
const state = computed(() => settings.fields[field.value.path])
const epoch = appState.recoveryEpoch
const instance = appState.app.coreInstanceId
const routeAvailable = computed(() => field.value.sensitivity === 'sensitive' && field.value.secret_route === 'secrets.set')
const blocked = computed(() => !routeAvailable.value || !editableHere(field.value) || !isSecret(field.value) || settings.unknownSave || epoch !== appState.recoveryEpoch || instance !== appState.app.coreInstanceId)
const secrets = new SecretDrafts(async (path, value) => {
  const latest = settings.meta?.fields.find((item) => item.path === path)
  return latest && !blocked.value ? setSecret(latest, value) : false
})
const configured = computed(() => field.value.configured === null ? 'Saved password status is unavailable.' : field.value.configured ? 'Password stored.' : 'No password stored.')
const saving = (): boolean => settings.fields[field.value.path]?.status === 'saving'

const protocol = computed(() => field.value.path === 'email.imap.password' ? 'imap'
  : field.value.path === 'email.smtp.password' ? 'smtp' : null)
const draft = computed(() => secrets.values[field.value.path])
const testing = ref(false)
const loginStatus = ref('')
const targetChanged = ref(false)
const staleRevision = ref<string>()
const loginRevision = computed(() => {
  const meta = settings.meta
  if (!protocol.value || !meta?.revision || blocked.value || appState.app.link !== 'ready' ||
      settings.metaEpoch !== epoch || settings.metaCoreInstanceId !== instance ||
      staleRevision.value === meta.revision || !meta.fields.includes(field.value) || (appState.settingsRevision &&
        appState.settingsRevision !== meta.revision && appState.settingsRevision !== settings.metaChange)) return null
  return meta.revision
})
const mailSaving = computed(() => Object.entries(settings.fields).some(([path, item]) =>
  path.startsWith('email.') && item?.status === 'saving'))
const canTest = computed(() => !!loginRevision.value && !mailSaving.value && !testing.value &&
  !targetChanged.value && (!!draft.value || field.value.configured === true))

// A refresh can replace the saved destination under a draft. Keep the draft for the existing
// Store/Cancel controls, but don't test it against a different account without fresh input.
const savedAccount = computed(() => {
  if (!protocol.value) return null
  const value = (path: string) => settings.meta?.fields.find(item => item.path === path && item.sensitivity === 'public')?.desired
  const prefix = `email.${protocol.value}`
  return { host: value(`${prefix}.host`), port: value(`${prefix}.port`), username: value(`${prefix}.username`), verify: value('email.tls_verify') }
})
const savedTarget = computed(() => JSON.stringify(savedAccount.value))
watch(savedTarget, () => { targetChanged.value = !!draft.value }, { flush: 'sync' })
watch(draft, () => { targetChanged.value = false }, { flush: 'sync' })

// A late answer belongs to the exact click, not to subsequent edits, even if reverted.
let generation = 0
watch([protocol, draft, savedTarget, loginRevision, mailSaving], () => {
  generation++
  loginStatus.value = ''
}, { flush: 'sync' })
onBeforeUnmount(() => { generation++; secrets.values[field.value.path] = undefined })

async function testLogin(): Promise<void> {
  const revision = loginRevision.value
  if (!canTest.value || !protocol.value || !revision) return
  const mine = generation
  testing.value = true
  loginStatus.value = 'Testing login…'
  let message = 'Could not confirm login. Check the saved mail settings and password.'
  try {
    const result = await odin.emailLoginTest({ protocol: protocol.value, expected_revision: revision,
      ...(draft.value ? { password: draft.value } : {}) })
    if (result.ok) message = result.result.accepted === true ? 'Login accepted.' : 'Login failed. Check the saved mail settings and password.'
    else if (result.error.code === 'stale_binding' && mine === generation) staleRevision.value = revision
  } catch {
    // Neither IPC exceptions nor server errors are safe to display with a credential-bearing request.
  } finally {
    testing.value = false
    if (mine === generation) loginStatus.value = message
  }
}
async function remove(): Promise<void> {
  if (blocked.value || saving()) return
  const shown = field.value
  if (await ask({ title: `Remove ${props.label.toLowerCase()}?`, message: 'The stored password will be removed. Enter a new password to connect again.', confirmLabel: 'Remove', danger: true })) {
    if (!blocked.value && !saving() && field.value === shown) await clearSecret(field.value)
  }
}
</script>

<template>
  <SettingsRow :label="label" :description="help" :control-id="id" full-width>
    <input :id="id" :value="blocked ? '' : secrets.values[field.path] ?? ''" type="password" autocomplete="new-password" placeholder="New password" :disabled="blocked" :aria-describedby="`${id}-status`" :aria-invalid="state?.status === 'error' || undefined" @input="secrets.values[field.path] = ($event.target as HTMLInputElement).value" />
    <button type="button" class="ghost" :aria-label="`${field.configured ? 'Replace' : 'Store'} ${label.toLowerCase()}`" :disabled="blocked || state?.status === 'saving' || !secrets.values[field.path]" @click="secrets.save(field.path)">{{ field.configured ? 'Replace' : 'Store' }}</button>
    <button v-if="field.configured" type="button" class="ghost danger-item" :aria-label="`Remove ${label.toLowerCase()}…`" :disabled="blocked || state?.status === 'saving'" @click="remove">Remove…</button>
    <button v-if="secrets.values[field.path]" type="button" class="ghost" :aria-label="`Cancel ${label.toLowerCase()} draft`" @click="secrets.values[field.path] = undefined">Cancel</button>
    <button v-if="protocol" type="button" class="ghost" :aria-label="`Test ${protocol.toUpperCase()} login`" :aria-describedby="`${id}-test-help`" :disabled="!canTest" @click="testLogin">Test login</button>
    <template #note>
      <p :id="`${id}-status`" class="settings-editor-note">{{ configured }}</p>
      <template v-if="protocol">
        <p :id="`${id}-test-help`" class="settings-editor-note">
          Test login uses the saved server and username<span v-if="loginRevision && savedAccount">: <bdi>{{ savedAccount.username || '(no username)' }}</bdi> at <bdi>{{ savedAccount.host || '(no server)' }}:{{ savedAccount.port }}</bdi></span>.
          Save server or username changes first. The test uses the entered password, or the stored one if blank. It does not save anything, read mail or send mail.
        </p>
        <p v-if="!loginRevision" role="status">Settings changed or are unavailable. Reopen Settings and check the saved server before testing.</p>
        <p v-else-if="targetChanged" role="status">The saved mail account changed. Check it, then re-enter or cancel the draft before testing.</p>
        <p v-else-if="loginStatus" role="status">{{ loginStatus }}</p>
      </template>
      <p v-if="state?.status === 'error'" role="status" class="settings-editor-error">{{ state.message }}</p>
      <p v-else-if="state?.status === 'saving'" role="status">Saving…</p>
      <p v-else-if="state?.status === 'saved'" role="status">Saved</p>
    </template>
  </SettingsRow>
</template>
