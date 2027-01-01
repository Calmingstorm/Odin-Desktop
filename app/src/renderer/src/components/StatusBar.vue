<script setup lang="ts">
// The header's local connection indicator and actionable status details.
import { computed } from 'vue'
import { COMMANDS } from '../commands'
import { providerNames, type ModelProvider } from '../model-picker'
import { openSettings, state } from '../store'
import { linkLabel, status } from '../stores/status'
import HeaderPopover from './HeaderPopover.vue'

const link = computed(() => linkLabel(state.app.link, state.app.linkProblem))
const current = computed(() => state.app.link === 'ready' && status.epoch === state.recoveryEpoch)
const core = computed(() => (current.value &&
  (!state.app.coreInstanceId || status.core?.core_instance_id === state.app.coreInstanceId) ? status.core : null))
const problems = computed(() => (core.value?.providers ?? [])
  .filter(p => ['degraded', 'unavailable', 'error', 'failed'].includes(p.health))
  .map(p => ({
    name: providerNames[p.name as ModelProvider] ?? p.name.charAt(0).toUpperCase() + p.name.slice(1),
    health: p.health,
    // Codex starts switched on, so without an account it stays "unavailable". While another provider
    // answers, that is a detail and not a warning.
    unused: !p.unusable && p.health === 'unavailable' && !!core.value?.model?.provider && core.value.model.provider !== p.name
  })))
const unknownEffects = computed(() => Object.entries(state.views).map(([id, view]) => ({
  id, count: view?.unresolved.reduce((sum, outcome) => sum + outcome.unknown_effects, 0) ?? 0
})))
function unknownMessage(skipChat?: string | null): string {
  const n = unknownEffects.value.reduce((sum, chat) => chat.id === skipChat ? sum : sum + chat.count, 0)
  return n ? `${n} ${n === 1 ? 'action with an unknown outcome' : 'actions with unknown outcomes'}` : ''
}
const history = computed(() => unknownMessage())
const warnings = computed(() => {
  const messages: string[] = []
  if (current.value && status.coreError) messages.push(status.coreError)
  if (core.value && core.value.phase !== 'ready') messages.push(`Odin is ${core.value.phase}`)
  if (current.value && status.usageError && !status.usageUnavailable) messages.push(status.usageError)
  if (state.app.unreceipted) messages.push(`${state.app.unreceipted} awaiting receipt`)
  if (state.app.cleanupWarning) messages.push('Cleanup needs attention')
  return messages
})
function issues(outcomes: string): string[] {
  return [...warnings.value, outcomes, ...problems.value.filter((p) => !p.unused).map((p) => `${p.name} ${p.health}`)].filter(Boolean)
}
// Never hide a lost connection behind a warning from a loaded chat.
const alerts = computed(() => issues(history.value))
const headline = computed(() => state.app.link === 'ready' && alerts.value.length ? alerts.value[0] : link.value)
const more = computed(() => alerts.value.length - (state.app.link === 'ready' ? 1 : 0))
const attention = computed(() => alerts.value.length > 0 || state.app.link === 'core-failed' || (state.app.link !== 'ready' && !!state.app.linkProblem))
// MessageList already announces new unknown outcomes in the active chat.
const announcement = computed(() => [link.value, ...issues(unknownMessage(state.activeId))].join(' · '))

function report(close: () => void): void {
  close()
  void COMMANDS.find((c) => c.name === 'status')?.run('')
}
</script>

<template>
  <div class="status">
    <span class="sr-only" role="status" aria-atomic="true">{{ announcement }}</span>
    <HeaderPopover id="connection-details" :class="['link', state.app.link, { 'has-warning': attention }]" heading="Connection to Odin"
      close-label="Close connection details" :aria-label="`${headline}${more > 0 ? ` +${more}` : ''} · Connection details`">
      <template #trigger>
        <span v-if="attention" class="attention" aria-hidden="true">!</span>
        <span v-else class="led" aria-hidden="true"></span>
        <span class="link-text" aria-hidden="true" :title="[link, ...alerts].join(' · ')">{{ headline }}</span>
        <span v-if="more > 0" class="more" aria-hidden="true">+{{ more }}</span>
      </template>
      <template #default="{ close }">
        <p>This link is to the Odin engine on this computer. It doesn’t check remote hosts or whether a model can answer.</p>
        <dl>
          <div><dt>Local engine</dt><dd>{{ link }}</dd></div>
          <div v-if="core?.version"><dt>Version</dt><dd>{{ core.version }}</dd></div>
          <div v-if="core?.model"><dt>Main model</dt><dd>{{ core.model.main }}</dd></div>
        </dl>
        <p v-for="(message, index) in warnings" :key="index" class="warning">{{ message }}</p>
        <p v-if="history" class="warning">Chat history: {{ history }} in loaded chats. Review in the affected chat.</p>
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
.status :deep(.link.ready:not(.has-warning)) { color: var(--muted); }
.status :deep(.link.core-failed) { color: var(--bad); }
.link-text { color: inherit; max-width: 30ch; overflow: hidden; text-overflow: ellipsis; }
.more { flex: none; font-weight: 600; }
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
