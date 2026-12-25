<script setup lang="ts">
import { computed, ref } from 'vue'

import { usePreferencesStore } from '@/stores/preferences'

import StreamMarkdown from './StreamMarkdown.vue'

/**
 * 思考过程区块：默认收起成一行，折叠态在标题与「点击展开」之间滚动展示思考内容摘要；
 * 点击标题可手动展开完整思考过程。没有思考内容时父组件不渲染本组件（降级时不占位）。
 */
const props = withDefaults(
  defineProps<{
    text: string
    /** 仍在接收思考增量 */
    live?: boolean
    /** 前端实测的思考耗时（毫秒） */
    durationMs?: number
    /** 后端返回的思考耗时（秒） */
    seconds?: number
  }>(),
  { live: false, durationMs: 0, seconds: 0 },
)

const preferences = usePreferencesStore()
// 默认收起；通用设置开启「默认展开思考过程」时初始即为展开，保留用户手动切换结果
const open = ref(preferences.prefs.reasoning_expanded === true)

const durationText = computed(() => {
  if (props.durationMs > 0) return `${(props.durationMs / 1000).toFixed(1)}s`
  if (props.seconds > 0) return `${props.seconds.toFixed(1)}s`
  return ''
})

const headTitle = computed(() => (props.live ? '正在深度思考' : '已深度思考'))

function cleanLine(value: string): string {
  return value
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/[#>*`_~]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/** 折叠态单行摘要：思考中显示最新一段进展，完成后显示开头摘要 */
const previewText = computed(() => {
  const raw = (props.text || '').trim()
  if (!raw) return ''
  if (props.live) {
    const lines = raw
      .split(/\r?\n/)
      .map((line) => cleanLine(line))
      .filter(Boolean)
    const last = lines.length ? lines[lines.length - 1] : cleanLine(raw)
    return last.length > 90 ? `…${last.slice(-90)}` : last
  }
  const flat = cleanLine(raw)
  return flat.length > 110 ? `${flat.slice(0, 110)}…` : flat
})
</script>

<template>
  <section class="reasoning-block" :class="{ open, live }" aria-label="模型思考过程">
    <button
      type="button"
      class="reasoning-head"
      :aria-expanded="open"
      @click="open = !open"
    >
      <span class="reasoning-title">{{ headTitle }}</span>
      <span v-if="durationText" class="reasoning-time">（用时 {{ durationText }}）</span>
      <span v-if="live" class="reasoning-dots" aria-hidden="true"><i /><i /><i /></span>
      <span
        v-if="!open && previewText"
        class="reasoning-preview"
        :title="previewText"
      >{{ previewText }}</span>
      <span v-else class="reasoning-spacer" />
      <span class="reasoning-action">{{ open ? '收起' : '点击展开' }}</span>
    </button>

    <div v-if="open" class="reasoning-body">
      <StreamMarkdown :markdown="text" :streaming="live" />
      <span v-if="live" class="reasoning-caret" aria-hidden="true" />
    </div>
  </section>
</template>