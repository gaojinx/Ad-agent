<script setup lang="ts">
import { ref } from 'vue'

defineProps<{
  summary: string
  count: number
  from?: string
  model?: string
  compressed?: boolean
}>()

const open = ref(false)
</script>

<template>
  <section class="context-carry">
    <div class="context-carry-head">
      <span class="context-carry-dot" aria-hidden="true"></span>
      <span class="context-carry-title">
        {{ count ? `已带入上一段对话最近 ${count} 条上下文` : '已带入上一段对话的上下文' }}
      </span>
      <span v-if="compressed && model" class="context-carry-model">由 {{ model }} 压缩</span>
      <span v-if="from" class="context-carry-from" :title="from">来自 {{ from }}</span>
      <button type="button" class="context-carry-toggle" @click="open = !open">
        {{ open ? '收起' : '查看摘要' }}
      </button>
    </div>
    <pre v-if="open" class="context-carry-body">{{ summary }}</pre>
  </section>
</template>

<style scoped>
.context-carry {
  margin: 0 0 16px;
  padding: 9px 12px;
  border: 1px dashed var(--border);
  border-radius: 8px;
  background: color-mix(in srgb, var(--muted) 3%, transparent);
}

.context-carry-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  color: var(--muted);
  font-size: 12px;
}

.context-carry-dot {
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--brand);
  opacity: 0.55;
}

.context-carry-title {
  flex: none;
  color: var(--text);
  font-weight: 550;
}

.context-carry-from {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.context-carry-model {
  flex: none;
  padding: 1px 6px;
  border-radius: 4px;
  background: color-mix(in srgb, var(--brand) 10%, transparent);
  color: var(--brand);
  font-size: 11px;
}

.context-carry-toggle {
  flex: none;
  margin-left: auto;
  padding: 0;
  border: none;
  background: none;
  color: var(--brand);
  font-size: 12px;
  cursor: pointer;
}

.context-carry-toggle:hover {
  text-decoration: underline;
}

.context-carry-body {
  margin: 9px 0 0;
  padding: 9px 10px;
  border-radius: 6px;
  background: var(--app-bg);
  color: var(--muted);
  font-family: inherit;
  font-size: 12px;
  line-height: 1.7;
  white-space: pre-wrap;
  word-break: break-word;
}
</style>
