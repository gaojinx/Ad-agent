<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import StreamMarkdown from './StreamMarkdown.vue'

/**
 * 思考过程区块：模型还在推理时实时滚动，正文开始后自动折叠成一行。
 * 没有思考内容时父组件不渲染本组件（降级时不占位）。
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

const open = ref(props.live)

// 思考进行中展开、正文开始后自动折叠；用户手动展开后不再被强制收起
watch(
  () => props.live,
  (live) => {
    open.value = live
  },
)

const durationText = computed(() => {
  if (props.durationMs > 0) return `${(props.durationMs / 1000).toFixed(1)}s`
  if (props.seconds > 0) return `${props.seconds.toFixed(1)}s`
  return ''
})

const headTitle = computed(() => (props.live ? '正在深度思考' : '已深度思考'))
</script>

<template>
  <section class="reasoning-block" :class="{ open, live }" aria-label="模型思考过程">
    <button
      type="button"
      class="reasoning-head"
      :aria-expanded="open"
      @click="open = !open"
    >
      <span class="reasoning-spark" aria-hidden="true">✦</span>
      <span class="reasoning-title">{{ headTitle }}</span>
      <span v-if="durationText" class="reasoning-time">（用时 {{ durationText }}）</span>
      <span v-if="live" class="reasoning-dots" aria-hidden="true"><i /><i /><i /></span>
      <span class="reasoning-spacer" />
      <span class="reasoning-action">{{ open ? '收起' : '点击展开' }}</span>
      <svg
        class="reasoning-chevron"
        :class="{ open }"
        viewBox="0 0 16 16"
        width="12"
        height="12"
        aria-hidden="true"
      >
        <path
          d="M4 6l4 4 4-4"
          fill="none"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    </button>

    <div v-if="open" class="reasoning-body">
      <StreamMarkdown :markdown="text" :streaming="live" />
      <span v-if="live" class="reasoning-caret" aria-hidden="true" />
    </div>
  </section>
</template>