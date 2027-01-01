<script setup lang="ts">
// The header's local connection indicator and actionable status details.
import { computed } from 'vue'
import { COMMANDS } from '../commands'
import { openSettings, state } from '../store'
import { linkLabel, status } from '../stores/status'
import HeaderPopover from './HeaderPopover.vue'

const link = computed(() => linkLabel(state.app.link, state.app.linkProblem))
const current = computed(() => state.app.link === 'ready' && status.epoch === state.recoveryEpoch)
const core = computed(() => (current.value &&
  (!state.app.coreInstanceId || status.core?.core_instance_id === state.app.coreInstanceId) ? status.core : null))
const problems = computed(() => (core.value?.providers ?? []).filter((p) => ['degraded', 'unavailable', 'error', 'failed'].includes(p.health)))
const unknownEffects = computed(() => Object.values(state.views).reduce((sum, view) => sum +
  (view?.unresolved.reduce((total, outcome) => total + outcome.unknown_effects, 0) ?? 0), 0))
const warnings = computed(() => {
  const messages: string[] = []
  if (current.value && status.coreError) messages.push(status.coreError)
  if (core.value && core.value.phase !== 'ready') messages.push(`Odin is ${core.value.phase}`)
  if (current.value && status.usageError && !status.usageUnavailable) messages.push(status.usageError)
  if (state.app.unreceipted) messages.push(`${state.app.unreceipted} awaiting receipt`)
  if (state.app.cleanupWarning) messages.push('Cleanup needs attention')
  return messages
})
const attention = computed(() => [...warnings.value, ...problems.value.map((p) => `${p.name} ${p.health}`)].join(' · '))
const description = computed(() => [link.value, attention.value].filter(Boolean).join(' · '))

function report(close: () => void): void {
  close()
  void COMMANDS.find((c) => c.name === 'status')?.run('')
}
</script>

<template>
  <div class="status">
    <span class="sr-only" role="status" aria-atomic="true">{{ description }}</span>
    <HeaderPopover id="connection-details" :class="['link', state.app.link]" heading="Connection to Odin"
      close-label="Close connection details" :aria-label="`${link} · Connection details${attention ? ' · Needs attention' : ''}`" :title="description">
      <template #trigger>
        <span class="led" aria-hidden="true"></span>
        <span class="link-text">{{ link }}</span>
        <span v-if="state.app.link === 'core-failed' || state.app.linkProblem && state.app.link !== 'ready'" class="attention" aria-hidden="true">!</span>
      </template>
      <template #default="{ close }">
        <p>This link is to the Odin engine on this computer. It doesn’t check remote hosts or whether a model can answer.</p>
        <dl>
          <div><dt>Local engine</dt><dd>{{ link }}</dd></div>
          <div v-if="core?.version"><dt>Version</dt><dd>{{ core.version }}</dd></div>
          <div v-if="core?.model"><dt>Main model</dt><dd>{{ core.model.main }}</dd></div>
        </dl>
        <p v-for="(message, index) in warnings" :key="index" class="warning">{{ message }}</p>
        <p v-if="unknownEffects">Chat history: {{ unknownEffects }} {{ unknownEffects === 1 ? 'action with an unknown outcome' : 'actions with unknown outcomes' }} in loaded chats. Review in the affected chat.</p>
        <button v-for="p in problems" :key="p.name" type="button" class="provider warning"
          :title="`Review ${p.name} in Models and providers`" @click="close(); openSettings('models')">{{ p.name }} {{ p.health }}</button>
        <p v-if="current && status.usageUnavailable && status.usageError">{{ status.usageError }}</p>
        <div class="report-actions">
          <button type="button" class="core-status" title="Open the full /status report." @click="report(close)">Status</button>
        </div>
      </template>
    </HeaderPopover>
  </div>
</template>

<style scoped>
.status { min-width: 0; }
.status :deep(.link) { max-width: 100%; color: var(--warn); }
.status :deep(.link.ready) { color: var(--muted); }
.status :deep(.link.core-failed) { color: var(--bad); }
.link-text { color: inherit; max-width: 14ch; overflow: hidden; text-overflow: ellipsis; }
.led {
  --light: currentColor;
  flex: none; width: 7px; height: 7px; border-radius: 50%; background: var(--light);
}
.ready .led { --light: var(--ok); }
.attention {
  flex: none; width: 16px; height: 16px; line-height: 16px; border-radius: 50%; color: var(--warn);
  background: color-mix(in srgb, var(--warn) 14%, transparent); font-weight: 700;
}
p { color: var(--muted); margin: 8px 0 0; font-size: 12.5px; }
dl { margin: 12px 0; }
dl div { display: flex; justify-content: space-between; gap: 12px; margin: 5px 0; }
dt { flex: none; color: var(--muted); }
dd { text-align: right; margin: 0; }
.warning { color: var(--warn); }
.provider { display: block; max-width: 100%; background: transparent; padding: 6px 0; border: 0; text-align: left; text-decoration: underline; text-underline-offset: 3px; }
@media (max-width: 600px) {
  .link-text { display: none; }
  .status :deep(.link) { min-width: 34px; padding-inline: 8px; }
}
</style>
