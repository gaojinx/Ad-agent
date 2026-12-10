<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'

const props = withDefaults(
  defineProps<{
    /** 最终展示文本，数字部分会被提取出来做滚动动画 */
    text: string
    duration?: number
  }>(),
  { duration: 900 },
)

interface ParsedText {
  prefix: string
  suffix: string
  target: number | null
  decimals: number
  grouped: boolean
}

function parseText(raw: string): ParsedText {
  const text = raw ?? ''
  const match = text.match(/-?\d[\d,]*(?:\.\d+)?/)
  if (!match || match.index === undefined) {
    return { prefix: text, suffix: '', target: null, decimals: 0, grouped: false }
  }
  const token = match[0]
  const target = Number(token.replace(/,/g, ''))
  if (!Number.isFinite(target)) {
    return { prefix: text, suffix: '', target: null, decimals: 0, grouped: false }
  }
  return {
    prefix: text.slice(0, match.index),
    suffix: text.slice(match.index + token.length),
    target,
    decimals: (token.split('.')[1] ?? '').length,
    grouped: token.includes(','),
  }
}

const parsed = computed(() => parseText(props.text))
const current = ref(0)
let raf = 0
let from = 0
let to = 0
let startedAt = 0

const display = computed(() => {
  if (parsed.value.target === null) return props.text
  const body = parsed.value.grouped
    ? current.value.toLocaleString('zh-CN', {
        minimumFractionDigits: parsed.value.decimals,
        maximumFractionDigits: parsed.value.decimals,
      })
    : current.value.toFixed(parsed.value.decimals)
  return `${parsed.value.prefix}${body}${parsed.value.suffix}`
})

function reducedMotion(): boolean {
  return (
    typeof window !== 'undefined' &&
    window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches === true
  )
}

function stop(): void {
  if (raf) {
    cancelAnimationFrame(raf)
    raf = 0
  }
}

function animate(target: number): void {
  stop()
  if (reducedMotion() || target === current.value) {
    current.value = target
    return
  }
  from = current.value
  to = target
  startedAt = performance.now()
  const step = (now: number): void => {
    const progress = Math.min(Math.max((now - startedAt) / props.duration, 0), 1)
    // easeOutCubic：前段快、尾段收得稳，接近数字滚轮停下的手感
    const eased = 1 - Math.pow(1 - progress, 3)
    current.value = from + (to - from) * eased
    if (progress < 1) {
      raf = requestAnimationFrame(step)
    } else {
      current.value = target
      raf = 0
    }
  }
  raf = requestAnimationFrame(step)
}

watch(
  () => parsed.value,
  (value) => {
    if (value.target === null) {
      stop()
      current.value = 0
      return
    }
    animate(value.target)
  },
  { immediate: true, flush: 'post' },
)

onBeforeUnmount(stop)
</script>

<template>
  <span class="rolling-number" :aria-label="text">{{ display }}</span>
</template>
