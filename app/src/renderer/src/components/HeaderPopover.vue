<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'

defineOptions({ inheritAttrs: false })
defineProps<{ id: string; heading: string; closeLabel: string }>()
const trigger = ref<HTMLButtonElement | null>(null)
const panel = ref<HTMLElement | null>(null)
const expanded = ref(false)
function place(): void {
  if (!trigger.value?.getBoundingClientRect || !panel.value) return
  const rect = trigger.value.getBoundingClientRect()
  panel.value.style.top = `${rect.bottom + 9}px`
  panel.value.style.right = `${Math.max(12, Math.min(window.innerWidth - rect.right, window.innerWidth - 338))}px`
  panel.value.style.maxHeight = `${Math.max(80, window.innerHeight - rect.bottom - 21)}px`
}
function toggle(open: boolean): void {
  expanded.value = open
  if (open) {
    place()
    window.addEventListener?.('resize', place)
  } else window.removeEventListener?.('resize', place)
}
onBeforeUnmount(() => { if (expanded.value) toggle(false) })

function close(): void {
  panel.value?.hidePopover?.()
  trigger.value?.focus?.()
}

function leave(event: FocusEvent): void {
  const next = event.relatedTarget as Node | null
  if (expanded.value && next && next !== trigger.value && !panel.value?.contains(next)) panel.value?.hidePopover()
}
</script>

<template>
  <!-- Native popovers handle Escape and outside clicks. Position explicitly, including on Electron versions without CSS anchors. -->
  <button ref="trigger" v-bind="$attrs" type="button" class="header-trigger" :popovertarget="id"
    aria-haspopup="dialog" :aria-controls="id" :aria-expanded="expanded" @focusout="leave">
    <slot name="trigger" />
  </button>
  <div :id="id" ref="panel" class="header-popover" popover="auto" role="dialog" :aria-labelledby="`${id}-title`"
    @beforetoggle="toggle($event.newState === 'open')" @focusout="leave">
    <div class="popover-title">
      <h2 :id="`${id}-title`">{{ heading }}</h2>
      <button type="button" autofocus :aria-label="closeLabel" :title="closeLabel" @click="close">
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M3 3l10 10M13 3L3 13" /></svg>
      </button>
    </div>
    <slot :close="close" />
  </div>
</template>

<style scoped>
.header-trigger {
  display: inline-flex; align-items: center; justify-content: center; gap: 8px; min-height: 34px;
  padding: 7px 11px; border: 1px solid transparent; border-radius: 20px; background: transparent;
  font-size: 12.5px; line-height: 18px; white-space: nowrap;
}
.header-trigger:hover, .header-trigger[aria-expanded=true], .popover-title button:hover { background: var(--over); color: var(--fg); }
.header-popover {
  --width: min(326px, 100vw - 24px);
  position: fixed; margin: 0; box-sizing: border-box; width: var(--width);
  inset: 56px 18px auto auto;
  height: max-content; overflow: auto; overscroll-behavior: contain;
  border: 1px solid var(--rim); border-radius: 17px; padding: 17px 19px;
  background: var(--raise); color: var(--fg); box-shadow: 0 12px 36px #0003;
  font-size: 13px; font-weight: 400; line-height: 1.5; text-align: left; white-space: normal; overflow-wrap: anywhere;
}
.popover-title { display: flex; align-items: center; gap: 10px; margin-bottom: 10px; }
.popover-title h2 { font-size: 15px; font-weight: 600; margin: 0; }
.popover-title button {
  display: grid; place-items: center; flex: none; width: 28px; height: 28px;
  margin-left: auto; border: 0; border-radius: 8px; background: transparent; color: var(--muted);
}
.header-popover :deep(.report-actions) {
  display: flex; align-items: center; justify-content: flex-end; gap: 8px; flex-wrap: wrap;
  margin-top: 14px; padding-top: 13px; border-top: 1px solid var(--line);
}
.header-popover :deep(.report-actions button) {
  padding: 6px 11px; border: 1px solid var(--rim); border-radius: 9px; background: transparent; font-weight: 500;
}
.header-popover :deep(.report-actions button:hover) { background: var(--over); }
</style>
