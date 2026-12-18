<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { Refresh, Search, Share } from '@element-plus/icons-vue'

import { getSessionTurns, getSessions } from '@/api/chat'
import { ApiError } from '@/api/http'
import type { SessionSummary, SessionTurn } from '@/api/types'
import ReportMarkdown from '@/components/chat/ReportMarkdown.vue'
import AsyncState from '@/components/common/AsyncState.vue'
import RoleAvatar from '@/components/common/RoleAvatar.vue'
import ShareManagerDialog from '@/components/ShareManagerDialog.vue'

const PAGE_SIZE = 20
const page = ref(1)

const items = ref<SessionSummary[]>([])
const loading = ref(false)
const loadingMore = ref(false)
const hasMore = ref(false)
const loaded = ref(false)
const loadError = ref('')
const loadMoreError = ref('')
const keyword = ref('')
const ownerFilter = ref('')
let loadSeq = 0

const drawerVisible = ref(false)
const drawerLoading = ref(false)
const drawerError = ref('')
const detailTitle = ref('')
const detailOwner = ref('')
const detailRow = ref<SessionSummary | null>(null)
const currentSessionId = ref('')
const turns = ref<SessionTurn[]>([])
let turnSeq = 0
const shareDialogVisible = ref(false)
const shareDialogSessionId = ref('')
const shareDialogTitle = ref('')

const owners = computed(() => {
  const names = new Set<string>()
  for (const item of items.value) {
    if (item.owner_name) names.add(item.owner_name)
  }
  return [...names].sort((a, b) => a.localeCompare(b, 'zh-Hans-CN'))
})

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return items.value.filter((item) => {
    if (ownerFilter.value && item.owner_name !== ownerFilter.value) return false
    if (!kw) return true
    return (
      item.title.toLowerCase().includes(kw) ||
      (item.owner_name ?? '').toLowerCase().includes(kw)
    )
  })
})

const userCount = computed(() => new Set(items.value.map((item) => item.owner_id || '')).size)

const paged = computed(() => {
  const start = (page.value - 1) * PAGE_SIZE
  return filtered.value.slice(start, start + PAGE_SIZE)
})

function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message
  return error instanceof Error ? error.message : '操作失败'
}

function fmtTime(value: string): string {
  return value ? value.replace('T', ' ').slice(0, 16) : '—'
}

async function load(): Promise<void> {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const result = await getSessions(200, 'all', 0)
    if (seq !== loadSeq) return
    items.value = result.items
    hasMore.value = Boolean(result.has_more)
    loaded.value = true
    loadMoreError.value = ''
    const maxPage = Math.max(1, Math.ceil(filtered.value.length / PAGE_SIZE))
    if (page.value > maxPage) page.value = maxPage
  } catch (error) {
    if (seq !== loadSeq) return
    loadError.value = messageOf(error)
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

/** 分页加载更早的会话：每页 200 条，按会话 ID 去重追加 */
async function loadMore(): Promise<void> {
  if (loadingMore.value || !hasMore.value) return
  loadingMore.value = true
  loadMoreError.value = ''
  try {
    const result = await getSessions(200, 'all', items.value.length)
    const seen = new Set(items.value.map((item) => item.session_id))
    const appended = result.items.filter((item) => !seen.has(item.session_id))
    items.value = [...items.value, ...appended]
    hasMore.value = Boolean(result.has_more) && appended.length > 0
  } catch (error) {
    loadMoreError.value = messageOf(error)
  } finally {
    loadingMore.value = false
  }
}

async function fetchTurns(row: SessionSummary): Promise<void> {
  const seq = ++turnSeq
  drawerLoading.value = true
  drawerError.value = ''
  turns.value = []
  try {
    const result = await getSessionTurns(row.session_id, 100, 'all')
    if (seq !== turnSeq) return
    turns.value = result.turns
  } catch (error) {
    if (seq !== turnSeq) return
    drawerError.value = messageOf(error)
  } finally {
    if (seq === turnSeq) drawerLoading.value = false
  }
}

async function openTurns(row: SessionSummary): Promise<void> {
  detailRow.value = row
  detailTitle.value = row.title || '未命名会话'
  detailOwner.value = row.owner_name || '未知账号'
  currentSessionId.value = row.session_id
  drawerVisible.value = true
  await fetchTurns(row)
}

function retryTurns(): void {
  if (detailRow.value) void fetchTurns(detailRow.value)
}

function openShareManager(fromSession = false): void {
  shareDialogSessionId.value = fromSession ? currentSessionId.value : ''
  shareDialogTitle.value = fromSession ? detailTitle.value : ''
  shareDialogVisible.value = true
}

function onFilterChange(): void {
  page.value = 1
}

onMounted(load)
</script>

<template>
  <div class="settings-view" v-loading="loading && loaded">
    <div class="settings-inner wide">
      <header class="page-head">
        <div class="page-title">
          <h1>全部会话</h1>
          <p>全部账号的会话记录，只读。</p>
        </div>
        <div class="page-actions">
          <el-button :icon="Share" @click="openShareManager(false)">分享管理</el-button>
          <el-button :loading="loading" @click="load"><el-icon><Refresh /></el-icon>刷新</el-button>
        </div>
      </header>

      <div v-if="loading && !loaded" class="list-panel">
        <AsyncState variant="loading" title="正在加载全部会话…" />
      </div>
      <div v-else-if="loadError && !loaded" class="list-panel">
        <AsyncState
          variant="error"
          title="会话列表加载失败"
          :description="loadError"
          @retry="load"
        />
      </div>
      <template v-else>
      <div class="list-toolbar">
        <el-input
          v-model="keyword"
          clearable
          placeholder="搜索标题或账号"
          class="list-search"
          @input="onFilterChange"
        >
          <template #prefix><el-icon><Search /></el-icon></template>
        </el-input>
        <el-select
          v-model="ownerFilter"
          class="list-filter"
          placeholder="全部账号"
          clearable
          @change="onFilterChange"
        >
          <el-option label="全部账号" value="" />
          <el-option v-for="name in owners" :key="name" :label="name" :value="name" />
        </el-select>
      </div>

      <AsyncState
        v-if="loadError"
        inline
        variant="error"
        title="刷新失败，显示的是上次加载的会话"
        :description="loadError"
        @retry="load"
      />

      <div v-if="loaded && !filtered.length" class="list-panel">
        <AsyncState
          variant="empty"
          :title="items.length ? '没有匹配的会话' : '暂无会话'"
          :description="
            items.length
              ? '换个关键词或账号筛选试试。'
              : '用户在智能问数里发起对话后，这里会自动汇总全部账号的会话记录。'
          "
        />
      </div>

      <template v-else>
      <div class="sessions-cards">
        <article v-for="row in paged" :key="row.session_id" class="session-card">
          <div class="session-card-head">
            <div class="owner-cell">
              <RoleAvatar
                :name="row.owner_name || '未知账号'"
                :role="
                  row.owner_role === 'super_admin'
                    ? 'super_admin'
                    : row.owner_role === 'admin'
                      ? 'admin'
                      : 'user'
                "
                :size="26"
              />
              <span>{{ row.owner_name || '未知账号' }}</span>
            </div>
            <time class="session-card-time">{{ fmtTime(row.updated_at) }}</time>
          </div>
          <p class="session-card-title">{{ row.title || '未命名会话' }}</p>
          <div class="session-card-foot">
            <span class="session-card-turns">{{ row.turn_count }} 轮对话</span>
            <button class="row-action pill session-card-open" type="button" @click="openTurns(row)">
              查看对话
            </button>
          </div>
        </article>
      </div>

      <el-table :data="paged" class="sessions-table" row-key="session_id" size="default">
        <el-table-column label="账号" width="170">
          <template #default="{ row }">
            <div class="owner-cell">
              <RoleAvatar
                :name="row.owner_name || '未知账号'"
                :role="
                  row.owner_role === 'super_admin'
                    ? 'super_admin'
                    : row.owner_role === 'admin'
                      ? 'admin'
                      : 'user'
                "
                :size="26"
              />
              <span>{{ row.owner_name || '未知账号' }}</span>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="会话标题" min-width="320">
          <template #default="{ row }">
            <span class="session-title" :title="row.title">{{ row.title || '未命名会话' }}</span>
          </template>
        </el-table-column>
        <el-table-column label="轮次" width="90">
          <template #default="{ row }">{{ row.turn_count }}</template>
        </el-table-column>
        <el-table-column label="最近更新" width="170">
          <template #default="{ row }">{{ fmtTime(row.updated_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="120" align="right">
          <template #default="{ row }">
            <el-button link type="primary" @click="openTurns(row)">查看对话</el-button>
          </template>
        </el-table-column>
      </el-table>

      <div class="sessions-foot">
        <span class="sessions-tip">
          共 {{ filtered.length }} 个会话 · 来自 {{ userCount }} 个账号
          <span v-if="hasMore">（还有更早的会话未加载）</span>
        </span>
        <el-button
          v-if="hasMore"
          size="small"
          :loading="loadingMore"
          @click="loadMore"
        >
          加载更早的会话
        </el-button>
        <el-pagination
          v-model:current-page="page"
          :page-size="PAGE_SIZE"
          :total="filtered.length"
          layout="prev, pager, next"
          background
          size="small"
          hide-on-single-page
        />
      </div>

      <AsyncState
        v-if="loadMoreError"
        inline
        variant="error"
        title="更早的会话加载失败"
        :description="loadMoreError"
        @retry="loadMore"
      />
      </template>
      </template>
    </div>

    <el-drawer v-model="drawerVisible" size="min(560px, 100vw)" append-to-body destroy-on-close>
      <template #header>
        <div class="drawer-head">
          <div class="drawer-head-row">
            <div>
              <p class="drawer-title">{{ detailTitle }}</p>
              <p class="drawer-sub">{{ detailOwner }}</p>
            </div>
            <el-button
              size="small"
              type="primary"
              plain
              :disabled="!turns.length"
              @click="openShareManager(true)"
            >
              分享与管理
            </el-button>
          </div>
        </div>
      </template>
      <div v-loading="drawerLoading" class="turn-list">
        <AsyncState
          v-if="drawerError"
          variant="error"
          compact
          title="对话记录加载失败"
          :description="drawerError"
          @retry="retryTurns"
        />
        <template v-else>
          <div v-for="turn in turns" :key="turn.seq" class="turn-item">
            <p class="turn-q">{{ turn.question || '（空问题）' }}</p>
            <p class="turn-time">{{ fmtTime(turn.created_at) }}</p>
            <ReportMarkdown v-if="turn.answer" class="turn-a" :markdown="turn.answer" />
            <p v-else class="turn-a">（无回答记录）</p>
          </div>
          <AsyncState
            v-if="!drawerLoading && !turns.length"
            variant="empty"
            compact
            title="这个会话没有留下轮次记录"
            description="可能只创建了会话但尚未发送问题。"
          />
        </template>
      </div>
    </el-drawer>

    <ShareManagerDialog
      v-model="shareDialogVisible"
      :session-id="shareDialogSessionId"
      :session-title="shareDialogTitle"
      allow-all
    />
  </div>
</template>

<style scoped>
.sessions-table {
  border-radius: 12px;
  overflow: hidden;
}

.sessions-cards {
  display: none;
}

.session-card {
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: 12px;
  background: var(--panel);
  box-shadow: 0 1px 2px rgba(31, 35, 40, 0.04);
}

.session-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.session-card-time {
  flex: none;
  color: var(--muted);
  font-size: 11.5px;
  white-space: nowrap;
}

.session-card-title {
  margin: 10px 0 0;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.session-card-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--border-muted);
}

.session-card-turns {
  color: var(--muted);
  font-size: 12px;
}

.session-card-open {
  min-height: 34px;
  padding: 6px 12px;
  color: var(--brand);
  font-size: 13px;
}

.owner-cell {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}

.session-title {
  display: inline-block;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  vertical-align: bottom;
}

.sessions-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 12px;
}

.sessions-tip {
  margin: 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.drawer-head {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.drawer-head-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.drawer-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}

.drawer-sub {
  margin: 0;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.turn-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  min-height: 120px;
}

.turn-item {
  padding: 12px 14px;
  border: 1px solid var(--el-border-color-lighter);
  border-radius: 10px;
}

.turn-q {
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 600;
}

.turn-time {
  margin: 0 0 8px;
  font-size: 11px;
  color: var(--el-text-color-secondary);
}

.turn-a {
  margin: 0;
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--el-text-color-regular);
  word-break: break-word;
}

.turn-a :deep(p) {
  margin: 0 0 6px;
}

.turn-a :deep(p:last-child) {
  margin-bottom: 0;
}

.turn-a :deep(ul),
.turn-a :deep(ol) {
  margin: 4px 0 6px;
  padding-left: 18px;
}

@media (max-width: 768px) {
  .sessions-table {
    display: none;
  }

  .sessions-cards {
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
}
</style>