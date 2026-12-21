<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'

import { Document, Fold, Picture, Search, VideoCamera } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'

import { searchSessions } from '@/api'
import type { SessionSearchItem } from '@/api/types'
import ExportDropdown from '@/components/common/ExportDropdown.vue'
import { formatSize } from '@/utils/format'

import { useChatStore, type ConversationExportFormat } from '@/stores/chat'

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
  kind: 'image' | 'video' | 'document'
  messageId: string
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
    if (message.status === 'pending') continue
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

/* 全库搜索：服务端 chat_turn 表 LIKE 匹配所有会话（含其他浏览器/重启前的历史） */
const searchAll = ref(false)
const remoteResults = ref<SessionSearchItem[]>([])
const remoteSearching = ref(false)

let remoteSearchSeq = 0
let remoteSearchTimer: number | undefined

watch([keyword, searchAll], ([kw, all]) => {
  // 防抖 + 序号保护：后发请求覆盖先发，清空关键词/切页时丢弃旧响应
  remoteSearchSeq += 1
  const seq = remoteSearchSeq
  if (remoteSearchTimer !== undefined) {
    window.clearTimeout(remoteSearchTimer)
    remoteSearchTimer = undefined
  }
  if (!all || !String(kw).trim()) {
    remoteResults.value = []
    remoteSearching.value = false
    return
  }
  const term = String(kw).trim()
  remoteSearching.value = true
  remoteSearchTimer = window.setTimeout(async () => {
    remoteSearchTimer = undefined
    try {
      const result = await searchSessions(term, 20)
      if (seq !== remoteSearchSeq) return
      remoteResults.value = result.items
    } catch {
      if (seq !== remoteSearchSeq) return
      remoteResults.value = []
    } finally {
      if (seq === remoteSearchSeq) remoteSearching.value = false
    }
  }, 250)
})

onBeforeUnmount(() => {
  if (remoteSearchTimer !== undefined) window.clearTimeout(remoteSearchTimer)
  remoteSearchSeq += 1
})

/** 全库结果点击：切换到对应会话（消息按时间就近展示，不逐条高亮） */
function openRemoteSession(item: SessionSearchItem): void {
  if (store.activeConversationId !== item.session_id) {
    void store.openConversation(item.session_id, item.title)
  }
}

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
  let queued = store.queue.length
  let anomalies = 0
  let latencySum = 0
  let latencyCount = 0
  for (const message of store.messages) {
    if (message.role === 'user') {
      questions += 1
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

/** 本地最多保留最近 20 条消息，超过时提示去数据管理页从服务端补齐 */
const PERSIST_LIMIT = 20
const hitPersistLimit = computed(() => store.messages.length >= PERSIST_LIMIT)

const CONVERSATION_EXPORT_OPTIONS = [
  { value: 'md', label: 'Markdown（.md）' },
  { value: 'txt', label: '纯文本（.txt）' },
  { value: 'json', label: 'JSON（.json）', divided: true },
]
const CONVERSATION_EXPORT_LABELS: Record<ConversationExportFormat, string> = {
  md: 'Markdown',
  txt: '纯文本',
  json: 'JSON',
}

function exportCurrent(format: string): void {
  const value = (['md', 'txt', 'json'].includes(format) ? format : 'md') as ConversationExportFormat
  if (store.exportConversation(store.activeConversationId, value)) {
    ElMessage.success(`已导出为 ${CONVERSATION_EXPORT_LABELS[value]} 文件`)
  }
}
</script>

<template>
  <aside ref="panelEl" class="conversation-panel">
    <header class="panel-head">
      <strong>对话面板</strong>
      <div class="panel-head-actions">
        <ExportDropdown
          v-if="store.messages.length"
          :options="CONVERSATION_EXPORT_OPTIONS"
          title="导出当前对话"
          @command="exportCurrent"
        />
        <el-button text size="small" title="收起面板" @click="emit('collapse')">
          <el-icon><Fold /></el-icon>
        </el-button>
      </div>
    </header>

    <section class="panel-section" data-section="search">
      <h3>搜索对话</h3>
      <el-input v-model="keyword" size="small" clearable placeholder="搜索问题、报告、附件名">
        <template #prefix>
          <el-icon><Search /></el-icon>
        </template>
        <template #append>
          <el-tooltip content="同时搜索服务端所有会话（含其他设备与重启前的历史）" placement="top" :enterable="false" :show-after="0" :hide-after="0">
            <el-switch v-model="searchAll" size="small" />
          </el-tooltip>
        </template>
      </el-input>

      <template v-if="searchAll">
        <div v-loading="remoteSearching" class="remote-search-hint">
          <span class="muted">全库模式：匹配所有会话的历史问答</span>
        </div>
        <ul v-if="remoteResults.length" class="search-results">
          <li v-for="item in remoteResults" :key="`${item.session_id}-${item.seq}`" @click="openRemoteSession(item)">
            <span class="result-role user">提问</span>
            <span class="result-snippet">{{ item.question }}</span>
            <span class="result-session muted">{{ item.title || item.session_id.slice(0, 8) }}</span>
          </li>
        </ul>
        <p v-else-if="keyword.trim() && !remoteSearching" class="panel-empty">所有会话中没有匹配内容</p>
      </template>

      <template v-else>
        <ul v-if="results.length" class="search-results">
          <li v-for="item in results" :key="item.id" @click="store.highlightMessage(item.id)">
            <span class="result-role" :class="item.role">{{ item.role === 'user' ? '提问' : '回答' }}</span>
            <span class="result-snippet">{{ item.snippet }}</span>
          </li>
        </ul>
        <p v-else-if="keyword.trim()" class="panel-empty">没有匹配的对话内容</p>
        <p v-else class="panel-empty">输入关键词检索本轮对话</p>
      </template>
    </section>

    <section class="panel-section" data-section="files">
      <h3>相关文件</h3>
      <ul v-if="relatedFiles.length" class="file-list">
        <li v-for="file in relatedFiles" :key="file.name" @click="store.highlightMessage(file.messageId)">
          <el-icon :size="14" class="file-icon">
            <VideoCamera v-if="file.kind === 'video'" />
            <Picture v-else-if="file.kind === 'image'" />
            <Document v-else />
          </el-icon>
          <span class="file-name" :title="file.name">{{ file.name }}</span>
          <span class="file-size">{{ formatSize(file.size) }}</span>
        </li>
      </ul>
      <p v-else class="panel-empty">本轮对话暂无附件</p>
      <p v-if="hitPersistLimit" class="panel-limit">
        仅保留最近 {{ PERSIST_LIMIT }} 条，更早可在「数据管理」恢复。
      </p>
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

<style scoped>
.panel-head-actions {
  display: flex;
  align-items: center;
  gap: 4px;
}
</style>
