<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { CopyDocument, Refresh, CirclePlus, Delete, Search } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'

import { clearFeedbackRecords, deleteFeedbackRecord, getFeedbackRecords } from '@/api/chat'
import type { FeedbackRecord } from '@/api/types'

const RATING_FILTERS: { value: '' | 'good' | 'bad'; label: string }[] = [
  { value: '', label: '全部' },
  { value: 'good', label: '好评' },
  { value: 'bad', label: '点踩' },
]

const PAGE_SIZE = 20

const records = ref<FeedbackRecord[]>([])
const total = ref(0)
const goodCount = ref(0)
const badCount = ref(0)
const hasMore = ref(false)
const enabled = ref(true)
const loading = ref(false)
const loadingMore = ref(false)
const filter = ref<'' | 'good' | 'bad'>('')
/** 按追踪码或问题片段检索，方便开发拿着日志里的追踪码直接定位这条反馈 */
const keyword = ref('')

const emptyText = computed(() =>
  enabled.value
    ? '还没有反馈记录，回答下方的 👍 / 👎 会实时写进这里'
    : '反馈存储未启用：后端数据库不可用时不会记录反馈',
)

function formatTime(value: string): string {
  return value || '—'
}

async function load(reset = true): Promise<void> {
  const flag = reset ? loading : loadingMore
  if (!reset && !hasMore.value) return
  flag.value = true
  try {
    const data = await getFeedbackRecords({
      rating: filter.value,
      q: keyword.value,
      limit: PAGE_SIZE,
      offset: reset ? 0 : records.value.length,
    })
    enabled.value = data.enabled
    total.value = data.total
    goodCount.value = data.good
    badCount.value = data.bad
    hasMore.value = data.has_more
    records.value = reset ? data.items : [...records.value, ...data.items]
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '反馈加载失败')
  } finally {
    flag.value = false
  }
}

function setFilter(value: '' | 'good' | 'bad'): void {
  if (filter.value === value) return
  filter.value = value
  records.value = []
  void load()
}

/** 追踪码检索：回车或清空时重新拉第一页 */
function searchRecords(): void {
  records.value = []
  void load()
}

async function copyTrace(requestId: string): Promise<void> {
  if (!requestId) return
  try {
    await navigator.clipboard.writeText(requestId)
    ElMessage.success(`已复制追踪码 ${requestId}`)
  } catch {
    ElMessage.error('复制失败，请手动选中复制')
  }
}

/** 删单条：同时解除它在提示词里的正例/负例作用 */
async function removeRecord(record: FeedbackRecord): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `删除「${record.question || '这条反馈'}」？删除后它不再参与提示词回流。`,
      '删除反馈',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    await deleteFeedbackRecord(record.id)
    records.value = records.value.filter((item) => item.id !== record.id)
    total.value -= 1
    if (record.rating === 'good') goodCount.value -= 1
    else badCount.value -= 1
    ElMessage.success('已删除，不再参与回流')
    if (!records.value.length) void load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '删除失败')
  }
}

/** 清空点踩：一次性移除所有负例 */
async function clearBad(): Promise<void> {
  try {
    await ElMessageBox.confirm(
      `清空 ${badCount.value} 条点踩记录？点踩理由将从负例中全部移除，不可恢复。`,
      '清空点踩记录',
      { confirmButtonText: '清空', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  try {
    const deleted = await clearFeedbackRecords('bad')
    ElMessage.success(`已清空 ${deleted} 条点踩记录`)
    records.value = []
    await load()
  } catch (error) {
    ElMessage.error(error instanceof Error ? error.message : '清空失败')
  }
}

onMounted(() => load())
</script>

<template>
  <div class="settings-view">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>回答反馈</h1>
          <p>点赞与点踩会写入 MySQL 的 suggestion_feedback，并回流到日报提示词作为正负例。</p>
        </div>
        <div class="page-actions">
          <el-tag size="small" effect="plain">好评 {{ goodCount }}</el-tag>
          <el-tag size="small" effect="plain" type="danger">点踩 {{ badCount }}</el-tag>
          <el-button :icon="Refresh" :loading="loading" @click="load()">刷新</el-button>
        </div>
      </header>

      <section class="settings-card">
        <div class="settings-card-head">
          <h2>反馈记录</h2>
          <span class="muted">共 {{ total }} 条 · 好评按 3 条作为正例、点踩按 5 条作为负例回流</span>
          <el-button
            class="head-action"
            type="danger"
            text
            size="small"
            :disabled="badCount === 0"
            @click="clearBad"
          >
            清空点踩{{ badCount ? `（${badCount}）` : '' }}
          </el-button>
        </div>

        <div class="fb-toolbar">
          <div class="mode-capsule">
            <button
              v-for="item in RATING_FILTERS"
              :key="item.value || 'all'"
              class="mode-btn"
              :class="{ active: filter === item.value }"
              type="button"
              @click="setFilter(item.value)"
            >
              {{ item.label }}
            </button>
          </div>
          <el-input
            v-model="keyword"
            class="fb-search"
            size="default"
            clearable
            placeholder="粘贴追踪码或输入问题片段"
            @keyup.enter="searchRecords"
            @clear="searchRecords"
          >
            <template #prefix><el-icon><Search /></el-icon></template>
          </el-input>
          <span class="fb-toolbar-hint">按时间倒序，每页 {{ PAGE_SIZE }} 条</span>
        </div>

        <div v-if="records.length" class="fb-list">
          <article v-for="record in records" :key="record.id" class="fb-item">
            <div class="fb-item-head">
              <span class="fb-badge" :class="record.rating === 'good' ? 'good' : 'bad'">
                {{ record.rating === 'good' ? '好评' : '点踩' }}
              </span>
              <span class="fb-question">{{ record.question || '（未记录问题）' }}</span>
              <span class="fb-time">{{ formatTime(record.created_at) }}</span>
              <el-button
                class="fb-del"
                text
                circle
                size="small"
                :icon="Delete"
                aria-label="删除这条反馈"
                @click="removeRecord(record)"
              />
            </div>

            <ul v-if="record.suggestions.length" class="fb-suggestions">
              <li v-for="(item, index) in record.suggestions" :key="index">{{ item }}</li>
            </ul>
            <p v-else-if="record.answer" class="fb-answer">{{ record.answer }}</p>

            <p v-if="record.reason" class="fb-reason">
              <span class="fb-reason-label">点踩理由</span>{{ record.reason }}
            </p>

            <div class="fb-trace" :class="{ empty: !record.request_id }">
              <span class="fb-trace-label">追踪码</span>
              <template v-if="record.request_id">
                <code
                  class="fb-trace-code"
                  title="点击复制，可直接拿去日志里检索"
                  @click="copyTrace(record.request_id)"
                >
                  {{ record.request_id }}
                </code>
                <el-button
                  class="fb-trace-copy"
                  text
                  size="small"
                  :icon="CopyDocument"
                  @click="copyTrace(record.request_id)"
                >
                  复制
                </el-button>
              </template>
              <span v-else class="fb-trace-none">这条反馈提交时没有带上追踪码</span>
              <span v-if="!record.suggestions.length" class="fb-meta-warn">
                未抽取到建议，本条不参与回流
              </span>
            </div>
          </article>
        </div>

        <div v-else class="fb-empty">
          <el-icon :size="18"><CirclePlus /></el-icon>
          <span>{{ emptyText }}</span>
          <el-button v-if="!enabled" size="small" text @click="load()">重试</el-button>
        </div>

        <div v-if="hasMore" class="fb-more">
          <el-button :loading="loadingMore" @click="load(false)">加载更多</el-button>
        </div>
      </section>
    </div>
  </div>
</template>

<style scoped>
.settings-card-head {
  align-items: center;
}

.settings-card-head .muted {
  flex: 1;
  min-width: 0;
}

.fb-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-bottom: 16px;
}

.fb-toolbar-hint {
  font-size: 12px;
  color: var(--muted);
}

.fb-search {
  width: 260px;
}

.fb-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.fb-item {
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  transition:
    border-color 0.18s ease,
    box-shadow 0.35s ease,
    transform 0.35s cubic-bezier(0.34, 1.56, 0.64, 1);
}

.fb-item:hover {
  transform: translateY(-2px);
  box-shadow: 0 10px 24px rgba(31, 35, 40, 0.1);
}

.fb-item-head {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.fb-badge {
  flex: none;
  margin-top: 1px;
  padding: 1px 7px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
}

.fb-badge.good {
  color: #1a7f37;
  background: rgba(26, 127, 55, 0.1);
}

.fb-badge.bad {
  color: #cf222e;
  background: rgba(207, 34, 46, 0.1);
}

.fb-question {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  font-weight: 550;
  line-height: 1.5;
  word-break: break-word;
}

.fb-time {
  flex: none;
  font-size: 12px;
  color: var(--muted);
  font-variant-numeric: tabular-nums;
}

/* 删除按钮默认淡出，hover 才明显，避免每条记录都抢视线 */
.fb-del {
  flex: none;
  margin: -4px -6px 0 0;
  opacity: 0.35;
  transition: opacity 0.18s ease, color 0.18s ease;
}

.fb-item:hover .fb-del,
.fb-del:focus-visible {
  opacity: 1;
}

.fb-del:hover {
  color: #cf222e;
}

.fb-suggestions {
  margin: 8px 0 0;
  padding-left: 16px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
  line-height: 1.55;
  color: var(--text);
}

.fb-suggestions li::marker {
  color: var(--muted);
}

.fb-answer {
  display: -webkit-box;
  margin: 8px 0 0;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--muted);
  word-break: break-word;
}

.fb-reason {
  margin: 8px 0 0;
  padding: 7px 10px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--muted) 9%, transparent);
  font-size: 12.5px;
  line-height: 1.5;
  color: var(--text);
  word-break: break-word;
}

.fb-reason-label {
  margin-right: 8px;
  color: var(--muted);
}

.fb-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  font-size: 11.5px;
  color: var(--muted);
}

/* 追踪码：开发排查用，给足可读性和一键复制，不淹没在灰字里 */
.fb-trace {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
  padding-top: 9px;
  border-top: 1px dashed var(--border);
}

.fb-trace-label {
  flex: none;
  font-size: 11.5px;
  color: var(--muted);
}

.fb-trace-code {
  padding: 2px 8px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--muted) 10%, transparent);
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12px;
  letter-spacing: 0.2px;
  color: var(--text);
  cursor: copy;
  user-select: all;
}

.fb-trace-code:hover {
  background: color-mix(in srgb, var(--muted) 18%, transparent);
}

.fb-trace-copy {
  margin-left: -4px;
}

.fb-trace-none {
  font-size: 11.5px;
  color: var(--muted);
}

.fb-meta-warn {
  color: #9a6700;
}

.fb-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 34px 0;
  font-size: 13px;
  color: var(--muted);
}

.fb-more {
  display: flex;
  justify-content: center;
  margin-top: 16px;
}
</style>
