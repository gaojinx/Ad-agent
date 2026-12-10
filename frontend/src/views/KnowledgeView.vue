<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Refresh, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import {
  approvePendingKnowledge,
  deleteAutoKnowledge,
  getKnowledge,
  getPendingKnowledge,
  rejectPendingKnowledge,
} from '@/api'
import type { KnowledgeItem, PendingKnowledgeItem } from '@/api/types'

const loading = ref(false)
const saving = ref('')
const keyword = ref('')
const pending = ref<PendingKnowledgeItem[]>([])
const active = ref<KnowledgeItem[]>([])
const detailVisible = ref(false)
const detail = ref<PendingKnowledgeItem | null>(null)

const kw = computed(() => keyword.value.trim().toLowerCase())

const filteredPending = computed(() => {
  if (!kw.value) return pending.value
  return pending.value.filter((item) =>
    [item.title, item.name, item.summary, item.body, ...item.keywords].some((field) =>
      field.toLowerCase().includes(kw.value),
    ),
  )
})

const filteredActive = computed(() => {
  if (!kw.value) return active.value
  return active.value.filter((item) =>
    [item.title, item.name, item.summary, ...item.keywords].some((field) =>
      field.toLowerCase().includes(kw.value),
    ),
  )
})

const autoActive = computed(() => active.value.filter((item) => item.auto))

function formatTime(value: string): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('zh-CN', { hour12: false })
}

function notifyPendingChanged(): void {
  window.dispatchEvent(new Event('knowledge-pending-changed'))
}

function openDetail(item: PendingKnowledgeItem): void {
  detail.value = item
  detailVisible.value = true
}

async function load(): Promise<void> {
  loading.value = true
  try {
    const [pendingResult, activeResult] = await Promise.all([getPendingKnowledge(), getKnowledge()])
    pending.value = pendingResult.items
    active.value = activeResult.items
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '知识库加载失败')
  } finally {
    loading.value = false
  }
}

async function approve(item: PendingKnowledgeItem): Promise<void> {
  saving.value = item.name
  try {
    await approvePendingKnowledge(item.name)
    ElMessage.success(`已通过「${item.title}」，后续问答可引用`)
    detailVisible.value = false
    await load()
    notifyPendingChanged()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '审核失败')
  } finally {
    saving.value = ''
  }
}

async function reject(item: PendingKnowledgeItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `丢弃「${item.title}」？丢弃后不会进入知识库，也不参与后续问答。`,
      '丢弃待审核知识',
      { type: 'warning', confirmButtonText: '丢弃', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  saving.value = item.name
  try {
    await rejectPendingKnowledge(item.name)
    ElMessage.success('已丢弃')
    detailVisible.value = false
    await load()
    notifyPendingChanged()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '丢弃失败')
  } finally {
    saving.value = ''
  }
}

async function removeAuto(item: KnowledgeItem): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除自动学习知识「${item.title}」？删除后不再参与报告引用。`,
      '删除自动知识',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  saving.value = item.name
  try {
    await deleteAutoKnowledge(item.name)
    ElMessage.success('已删除')
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  } finally {
    saving.value = ''
  }
}

onMounted(() => {
  void load()
})
</script>

<template>
  <div class="settings-view knowledge-view" v-loading="loading">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>知识库</h1>
          <p>
            自动学习的行业知识先进入待审核区，通过后才会被报告引用；当前待审核
            {{ pending.length }} 条，已启用 {{ active.length }} 条。
          </p>
        </div>
        <div class="page-actions">
          <el-button :icon="Refresh" :loading="loading" @click="load">刷新</el-button>
        </div>
      </header>

      <div class="list-toolbar">
        <el-input v-model="keyword" clearable placeholder="搜索标题、关键词或正文" class="list-search">
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <span class="knowledge-count">自动知识 {{ autoActive.length }} 条</span>
      </div>

      <section class="knowledge-section">
        <div class="knowledge-section-head">
          <div>
            <h2>待审核</h2>
            <p>只有通过审核的条目才会进入检索；丢弃后不会保留。</p>
          </div>
          <el-tag v-if="pending.length" type="warning" effect="plain" round>
            {{ pending.length }} 条待处理
          </el-tag>
        </div>

        <div class="list-panel">
          <div class="list-panel-scroll">
            <div class="list-head knowledge-head">
              <span>知识条目</span>
              <span>关键词</span>
              <span>来源时间</span>
              <span>操作</span>
            </div>

            <div v-for="item in filteredPending" :key="item.name" class="list-row knowledge-row">
              <div class="list-cell">
                <div class="list-cell-strong">
                  {{ item.title }}
                  <el-tag size="small" type="warning" effect="plain" round>待审核</el-tag>
                </div>
                <div class="list-cell-sub knowledge-summary">{{ item.summary }}</div>
              </div>
              <div class="list-cell knowledge-keywords">
                <el-tag v-for="word in item.keywords" :key="`${item.name}-${word}`" size="small" effect="plain" round>
                  {{ word }}
                </el-tag>
              </div>
              <div class="list-cell knowledge-time">{{ formatTime(item.created_at) }}</div>
              <div class="list-cell list-actions">
                <button class="row-action" type="button" @click="openDetail(item)">查看</button>
                <button
                  class="row-action pill"
                  type="button"
                  :disabled="saving === item.name"
                  @click="approve(item)"
                >
                  通过
                </button>
                <button
                  class="row-action danger"
                  type="button"
                  :disabled="saving === item.name"
                  @click="reject(item)"
                >
                  丢弃
                </button>
              </div>
            </div>

            <p v-if="!filteredPending.length" class="list-empty">
              {{ pending.length ? '没有匹配的待审核知识' : '暂无待审核知识。成功取数问答后，Agent 会自动提炼并放到这里。' }}
            </p>
          </div>
        </div>
      </section>

      <section class="knowledge-section">
        <div class="knowledge-section-head">
          <div>
            <h2>已启用</h2>
            <p>报告阶段按问句关键词自动引用，最多取 2 条；带「自动学习」标记的条目可删除。</p>
          </div>
        </div>

        <div class="list-panel">
          <div class="list-panel-scroll">
            <div class="list-head knowledge-head">
              <span>知识条目</span>
              <span>关键词</span>
              <span>类型</span>
              <span>操作</span>
            </div>

            <div v-for="item in filteredActive" :key="item.name" class="list-row knowledge-row">
              <div class="list-cell">
                <div class="list-cell-strong" :title="item.title">{{ item.title }}</div>
                <div class="list-cell-sub knowledge-summary">{{ item.summary }}</div>
              </div>
              <div class="list-cell knowledge-keywords">
                <el-tag v-for="word in item.keywords" :key="`${item.name}-${word}`" size="small" effect="plain" round>
                  {{ word }}
                </el-tag>
              </div>
              <div class="list-cell">
                <el-tag v-if="item.auto" size="small" type="success" effect="plain" round>自动学习</el-tag>
                <span v-else class="knowledge-static">内置</span>
              </div>
              <div class="list-cell list-actions">
                <button
                  v-if="item.auto"
                  class="row-action danger"
                  type="button"
                  :disabled="saving === item.name"
                  @click="removeAuto(item)"
                >
                  删除
                </button>
                <span v-else class="knowledge-static">不可删除</span>
              </div>
            </div>

            <p v-if="!filteredActive.length" class="list-empty">
              {{ active.length ? '没有匹配的已启用知识' : '暂无已启用知识' }}
            </p>
          </div>
        </div>
      </section>
    </div>

    <el-drawer
      v-model="detailVisible"
      :title="detail?.title"
      size="min(560px, 100vw)"
      append-to-body
      destroy-on-close
    >
      <div v-if="detail" class="knowledge-detail">
        <div class="knowledge-detail-meta">
          <el-tag size="small" type="warning" effect="plain" round>待审核</el-tag>
          <span>{{ formatTime(detail.created_at) }}</span>
          <span>{{ detail.name }}</span>
        </div>
        <div class="knowledge-detail-keywords">
          <el-tag v-for="word in detail.keywords" :key="`detail-${word}`" size="small" effect="plain" round>
            {{ word }}
          </el-tag>
        </div>
        <div class="knowledge-detail-body">{{ detail.body }}</div>
        <div v-if="detail.sources.length" class="knowledge-sources">
          <h3>学习来源</h3>
          <p v-for="source in detail.sources" :key="source">{{ source }}</p>
        </div>
        <div class="knowledge-detail-actions">
          <el-button type="primary" :loading="saving === detail.name" @click="approve(detail)">
            通过并启用
          </el-button>
          <el-button :disabled="saving === detail.name" @click="reject(detail)">丢弃</el-button>
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.knowledge-view .list-toolbar {
  justify-content: space-between;
}

.knowledge-count {
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}

.knowledge-section {
  margin-top: 26px;
}

.knowledge-section-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 12px;
}

.knowledge-section-head h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
}

.knowledge-section-head p {
  margin: 5px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.knowledge-head,
.knowledge-row {
  grid-template-columns: minmax(260px, 1.7fr) minmax(220px, 1.3fr) 150px 190px;
}

.knowledge-summary {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-height: 18px;
}

.knowledge-keywords {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

.knowledge-time,
.knowledge-static {
  color: var(--muted);
  font-size: 12px;
}

.knowledge-detail {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.knowledge-detail-meta,
.knowledge-detail-keywords {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  font-size: 12px;
}

.knowledge-detail-body {
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  color: var(--text);
  font-size: 13px;
  line-height: 1.8;
  white-space: pre-wrap;
}

.knowledge-sources h3 {
  margin: 0 0 6px;
  font-size: 13px;
}

.knowledge-sources p {
  margin: 4px 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.6;
}

.knowledge-detail-actions {
  display: flex;
  gap: 10px;
  padding-top: 4px;
}
</style>
