<script setup lang="ts">
import { ref } from 'vue'

import type { ToolCallView } from '@/stores/chat'

/**
 * 工具调用过程卡片：运行中默认展开显示参数，结束后自动收起只留一行结论。
 */
defineProps<{ calls: ToolCallView[] }>()

const opened = ref<Record<string, boolean>>({})

function isOpen(call: ToolCallView): boolean {
  return opened.value[call.id] ?? call.status === 'running'
}

function toggle(call: ToolCallView): void {
  opened.value = { ...opened.value, [call.id]: !isOpen(call) }
}

const STATE_LABEL: Record<ToolCallView['status'], string> = {
  running: '运行中',
  success: '已完成',
  failed: '失败',
}
</script>

<template>
  <div class="tool-calls">
    <article
      v-for="call in calls"
      :key="call.id"
      class="tool-call"
      :class="call.status"
    >
      <button type="button" class="tool-call-head" @click="toggle(call)">
        <span class="tool-call-badge" aria-hidden="true">
          <span v-if="call.status === 'running'" class="tool-spinner" />
          <svg v-else-if="call.status === 'success'" viewBox="0 0 16 16" width="11" height="11">
            <path
              d="M3 8.5l3.2 3.2L13 5"
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
              stroke-linejoin="round"
            />
          </svg>
          <svg v-else viewBox="0 0 16 16" width="11" height="11">
            <path
              d="M4 4l8 8M12 4l-8 8"
              fill="none"
              stroke="currentColor"
              stroke-width="1.8"
              stroke-linecap="round"
            />
          </svg>
        </span>
        <span class="tool-call-name">{{ call.name }}</span>
        <span class="tool-call-state">{{ STATE_LABEL[call.status] }}</span>
        <span class="tool-call-spacer" />
        <span class="tool-call-toggle">{{ isOpen(call) ? '收起' : '展开' }}</span>
      </button>
      <div v-if="isOpen(call)" class="tool-call-body">
        <p v-if="call.args" class="tool-call-row">
          <span class="tool-call-label">参数</span>
          <code class="tool-call-code">{{ call.args }}</code>
        </p>
        <p v-if="call.summary" class="tool-call-row">
          <span class="tool-call-label">结果</span>
          <span class="tool-call-text">{{ call.summary }}</span>
        </p>
      </div>
    </article>
  </div>
</template>