<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'

import { Document, Fold, Picture, Search } from '@element-plus/icons-vue'

import { useChatStore } from '@/stores/chat'

const props = defineProps<{ focusSection?: 'search' | 'files' | 'summary' | null }>()
const emit = defineEmits<{ (event: 'collapse'): void }>()

const store = useChatStore()
const keyword = ref('')
const panelEl = ref<HTMLElement | null>(null)

// 从右侧细条图标展开时，滚动到对应区块
watch(
  () => props.focusSection,
  async (section) => {
    if (!section) return
    await nextTick()
    panelEl.value
      ?.querySelector<HTMLElement>(`[data-section="${section}"]`)
      ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  },
  { immediate: true },
)

interface FileItem {
  name: string
  size: number
  kind: 'image' | 'document'
  messageId: string
}

function formatSize(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

/** 在匹配位置附近截取一段摘要文本 */
function snippet(text: string, index: number, keywordLength: number): string {
  const start = Math.max(0, index - 30)
  const end = Math.min(text.length, index + keywordLength + 30)
  const prefix = start > 0 ? '…' : ''
  const suffix = end < text.length ? '…' : ''
  return prefix + text.slice(start, end).replace(/\s+/g, ' ') + suffix
}

const results = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return []
  const out: { id: string; role: 'user' | 'assistant'; snippet: string }[] = []
  for (const message of store.messages) {
    if (message.status === 'queued' || message.status === 'pending') continue
    const parts: string[] = []
    if (message.role === 'user') parts.push(message.text)
    else parts.push(message.response?.report || message.error || '')
    for (const att of message.attachments ?? []) parts.push(`附件 ${att.name}`)
    const full = parts.join('\n')
    const index = full.toLowerCase().indexOf(kw)
    if (index < 0) continue
    out.push({ id: message.id, role: message.role, snippet: snippet(full, index, kw.length) })
    if (out.length >= 20) break
  }
  return out
})

const relatedFiles = computed<FileItem[]>(() => {
  const map = new Map<string, FileItem>()
  for (const message of store.messages) {
    for (const att of message.attachments ?? []) {
      if (!map.has(att.name)) {
        map.set(att.name, { name: att.name, size: att.size, kind: att.kind, messageId: message.id })
      }
    }
  }
  return [...map.values()]
})

const summary = computed(() => {
  let questions = 0
  let answered = 0
  let failed = 0
  let queued = 0
  let anomalies = 0
  let latencySum = 0
  let latencyCount = 0
  for (const message of store.messages) {
    if (message.role === 'user') {
      if (message.status === 'queued') queued += 1
      else questions += 1
      continue
    }
    if (message.status === 'success') {
      answered += 1
      anomalies += message.response?.anomalies?.length ?? 0
      if (message.response?.latency_ms) {
        latencySum += message.response.latency_ms
        latencyCount += 1
      }
    } else if (message.status === 'error') {
      failed += 1
    }
  }
  return {
    questions,
    answered,
    failed,
    queued,
    anomalies,
    avgLatency: latencyCount ? Math.round(latencySum / latencyCount / 100) / 10 : 0,
  }
})
</script>

<template>
  <aside ref="panelEl" class="conversation-panel">
    <header class="panel-head">
      <strong>对话面板</strong>
      <el-button text size="small" title="收起面板" @click="emit('collapse')">
        <el-icon><Fold /></el-icon>
      </el-button>
    </header>

    <section class="panel-section" data-section="search">
      <h3>搜索对话</h3>
      <el-input v-model="keyword" size="small" clearable placeholder="搜索问题、报告、附件名">
        <template #prefix>
          <el-icon><Search /></el-icon>
        </template>
      </el-input>
      <ul v-if="results.length" class="search-results">
        <li v-for="item in results" :key="item.id" @click="store.highlightMessage(item.id)">
          <span class="result-role" :class="item.role">{{ item.role === 'user' ? '提问' : '回答' }}</span>
          <span class="result-snippet">{{ item.snippet }}</span>
        </li>
      </ul>
      <p v-else-if="keyword.trim()" class="panel-empty">没有匹配的对话内容</p>
      <p v-else class="panel-empty">输入关键词检索本轮对话</p>
    </section>

    <section class="panel-section" data-section="files">
      <h3>相关文件</h3>
      <ul v-if="relatedFiles.length" class="file-list">
        <li v-for="file in relatedFiles" :key="file.name" @click="store.highlightMessage(file.messageId)">
          <el-icon :size="14" class="file-icon">
            <Picture v-if="file.kind === 'image'" />
            <Document v-else />
          </el-icon>
          <span class="file-name" :title="file.name">{{ file.name }}</span>
          <span class="file-size">{{ formatSize(file.size) }}</span>
        </li>
      </ul>
      <p v-else class="panel-empty">本轮对话暂无附件</p>
    </section>

    <section class="panel-section" data-section="summary">
      <h3>任务摘要</h3>
      <div class="summary-grid">
        <div class="summary-item">
          <strong>{{ summary.questions }}</strong>
          <span>提问</span>
        </div>
        <div class="summary-item">
          <strong>{{ summary.answered }}</strong>
          <span>已回答</span>
        </div>
        <div class="summary-item">
          <strong :class="{ danger: summary.failed > 0 }">{{ summary.failed }}</strong>
          <span>失败</span>
        </div>
        <div class="summary-item">
          <strong :class="{ brand: summary.queued > 0 }">{{ summary.queued }}</strong>
          <span>排队中</span>
        </div>
        <div class="summary-item">
          <strong :class="{ danger: summary.anomalies > 0 }">{{ summary.anomalies }}</strong>
          <span>发现异常</span>
        </div>
        <div class="summary-item">
          <strong>{{ summary.avgLatency }}s</strong>
          <span>平均耗时</span>
        </div>
      </div>
    </section>
  </aside>
</template>
