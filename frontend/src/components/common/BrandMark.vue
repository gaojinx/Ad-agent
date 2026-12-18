<script setup lang="ts">
import { useId } from 'vue'

withDefaults(
  defineProps<{
    /** 显示边长（像素），内部图形按 40×40 等比缩放 */
    size?: number
    /** 纯装饰场景设为 true，读取到的无障碍名称由外层文本承担 */
    decorative?: boolean
    label?: string
  }>(),
  {
    size: 32,
    decorative: false,
    label: 'Ad Agent',
  },
)

const uid = useId()
const bgId = `brand-mark-bg-${uid}`
const lineId = `brand-mark-line-${uid}`
</script>

<template>
  <svg
    class="brand-mark-svg"
    :width="size"
    :height="size"
    viewBox="0 0 40 40"
    :role="decorative ? undefined : 'img'"
    :aria-label="decorative ? undefined : label"
    :aria-hidden="decorative ? 'true' : undefined"
  >
    <defs>
      <linearGradient :id="bgId" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#0b3b66" />
        <stop offset="52%" stop-color="#102a5c" />
        <stop offset="100%" stop-color="#241b5e" />
      </linearGradient>
      <linearGradient :id="lineId" x1="0" y1="1" x2="1" y2="0">
        <stop offset="0%" stop-color="#7dd3fc" />
        <stop offset="55%" stop-color="#93c5fd" />
        <stop offset="100%" stop-color="#d8b4fe" />
      </linearGradient>
    </defs>
    <rect
      x="1"
      y="1"
      width="38"
      height="38"
      rx="12"
      :fill="`url(#${bgId})`"
      stroke="rgba(148, 197, 255, 0.42)"
      stroke-width="1"
    />
    <path
      d="M9.5 26.5 16 19.4l5.1 4.2 8.9-10.4"
      fill="none"
      :stroke="`url(#${lineId})`"
      stroke-width="2.8"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
    <circle cx="30" cy="13.2" r="4.4" fill="rgba(125, 211, 252, 0.22)" />
    <circle cx="30" cy="13.2" r="2.5" fill="#e0f2fe" />
  </svg>
</template>

<style scoped>
.brand-mark-svg {
  display: block;
  flex-shrink: 0;
}
</style>