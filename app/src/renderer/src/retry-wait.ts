import { ref, watch } from 'vue'

function milliseconds(deadline: unknown, now: number): number {
  const end = typeof deadline === 'number' ? Math.round(deadline * 1000) : NaN
  return Number.isFinite(end) ? Math.max(0, end - now) : 0
}

/** One clock per visible list, only while waiting. Recompute from the core's Unix deadlines after sleep or replay. */
export function useRetryClock(deadlines: () => unknown[]) {
  const now = ref(Date.now())
  watch(deadlines, (values, _, onCleanup) => {
    let timer: ReturnType<typeof setTimeout>
    function tick(): void {
      now.value = Date.now()
      let next = Infinity
      for (const value of values) {
        const left = milliseconds(value, now.value)
        if (left > 0) next = Math.min(next, left % 1000 || 1000)
      }
      if (Number.isFinite(next)) timer = setTimeout(tick, next)
    }
    tick()
    onCleanup(() => clearTimeout(timer))
  }, { immediate: true })
  return (deadline: unknown): number => Math.ceil(milliseconds(deadline, now.value) / 1000)
}

export function retryLabel(seconds: number): string {
  return `OpenAI is busy. Trying again in ${seconds} second${seconds === 1 ? '' : 's'}.`
}
